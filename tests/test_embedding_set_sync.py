"""XMGPLAT-12428 -- reconciliation, resumable builds, the build lock, and the admin and CLI surfaces of embedding sets."""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from autolangchat.admin.admin_embedding_set_routes import register_admin_embedding_set_routes
from autolangchat.admin.admin_errors import register_admin_error_handlers
from autolangchat.commands.kb import kb_embedding_sets_drop
from autolangchat.db.kb_sqlite import SQLiteKBStore
from autolangchat.embeddings import EmbeddingClient, EmbeddingSetProgress, EmbeddingSetStatus
from autolangchat.embeddings.build import BuildProgress, BuildSettings, EmbeddingSetBuilder, RateLimiter, RetryPolicy
from autolangchat.embeddings.configuration import ConfiguredEmbeddingModels
from autolangchat.embeddings.reconciliation import EmbeddingSetReconciler, ReconciliationAction
from autolangchat.embeddings.service import EmbeddingSetService
from autolangchat.exceptions import (
    BedrockClientError,
    ConfigurationError,
    EmbeddingDimensionError,
    EmbeddingError,
    EmbeddingSetBusyError,
    EmbeddingSetInUseError,
)
from autolangchat.providers import EmbeddingModelProfile, ModelRef

Status = EmbeddingSetStatus
SMALL = EmbeddingModelProfile(ModelRef("local", "small"), 3, batch_size=2)
OTHER = EmbeddingModelProfile(ModelRef("local", "other"), 3, batch_size=2)
LEGACY = EmbeddingModelProfile(ModelRef("bedrock", "amazon.titan-embed-text-v1"), 1536, batch_size=25)
NO_WAIT = BuildSettings(retry=RetryPolicy(attempts=2, base_delay=0, max_delay=0), progress_interval=3600)


class FakeClock:
    def __init__(self):
        self.now = 100.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


class ScriptedClient(EmbeddingClient):
    """Embeds every text as ``[1, 0, 0]``; fails texts in ``poison``, everything while ``down``."""

    def __init__(self, profile: EmbeddingModelProfile, *, poison=(), down=False, width=None):
        super().__init__(profile)
        self.poison = set(poison)
        self.down = down
        self.width = width or profile.dimensions
        self.batches: list[list[str]] = []

    async def _embed(self, texts, purpose):
        self.batches.append(texts)
        if self.down or self.poison & set(texts):
            raise RuntimeError("provider said no")
        return [[1.0] + [0.0] * (self.width - 1) for _ in texts]


@pytest.fixture
def kb(tmp_path):
    store = SQLiteKBStore(str(tmp_path / "kb.db"))
    yield store
    store.close()


def _seed(kb, count: int, *, legacy: bool = False) -> list[str]:
    kb.add_document("doc", "content")
    ids = [f"c{i}" for i in range(count)]
    for index, chunk_id in enumerate(ids):
        if legacy:
            kb.add_chunk(chunk_id, "doc", f"text {index}", [0.5] * 1536, index)
        else:
            kb.conn.execute(
                "INSERT INTO chunks (id, document_id, content, chunk_index) VALUES (?, 'doc', ?, ?)",
                (chunk_id, f"text {index}", index),
            )
    kb.conn.commit()
    return ids


# -- policies -------------------------------------------------------------------------------------------------------


class TestRetryPolicy:
    async def test_retries_with_exponential_backoff(self):
        clock, calls = FakeClock(), []

        async def flaky():
            calls.append(1)
            if len(calls) < 3:
                raise EmbeddingError("throttled")
            return "ok"

        assert await RetryPolicy(attempts=3, base_delay=1, max_delay=10).run(flaky, clock.sleep) == "ok"
        assert clock.sleeps == [1, 2]

    async def test_gives_up_after_the_last_attempt(self):
        async def failing():
            raise EmbeddingError("down")

        with pytest.raises(EmbeddingError, match="down"):
            await RetryPolicy(attempts=2, base_delay=0).run(failing, FakeClock().sleep)

    @pytest.mark.parametrize(
        "error",
        [EmbeddingDimensionError("width"), ConfigurationError("config"), EmbeddingError("401", retryable=False)],
    )
    async def test_never_retries_a_final_error(self, error):
        clock = FakeClock()

        async def broken():
            raise error

        with pytest.raises(type(error)):
            await RetryPolicy(attempts=5).run(broken, clock.sleep)
        assert clock.sleeps == []

    def test_delay_is_capped(self):
        assert RetryPolicy(base_delay=1, max_delay=5).delay(10) == 5


class TestRateLimiter:
    async def test_spaces_calls_evenly(self):
        clock = FakeClock()
        limiter = RateLimiter(30, clock, clock.sleep)  # one every 2 s
        for _ in range(3):
            await limiter.acquire()
        assert clock.sleeps == [2.0, 2.0]

    async def test_no_limit(self):
        clock = FakeClock()
        limiter = RateLimiter(None, clock, clock.sleep)
        await limiter.acquire()
        await limiter.acquire()
        assert clock.sleeps == []


class TestBuildProgress:
    def test_eta_and_interval_logging(self, caplog):
        clock = FakeClock()
        progress = BuildProgress(SMALL.ref, total=10, interval=30, clock=clock)
        assert progress.eta_seconds is None
        clock.now += 10
        with caplog.at_level(logging.INFO):
            progress.record(embedded=2, failures=1)
            assert caplog.text == ""
            clock.now += 30
            progress.record(embedded=2, failures=0)
        assert "4/10 chunk(s) embedded, 1 failure(s)" in caplog.text
        assert progress.eta_seconds == pytest.approx(60.0)


# -- reconciliation -------------------------------------------------------------------------------------------------


class TestReconciliation:
    def test_plan(self, kb):
        store = kb.embedding_sets
        ready = store.update_status(store.create_set(SMALL), Status.READY)
        failed = store.update_status(store.create_set(OTHER), Status.FAILED, "boom")
        orphan = store.update_status(store.create_set(EmbeddingModelProfile(ModelRef("x", "gone"), 3)), Status.READY)
        old = store.update_status(store.create_set(EmbeddingModelProfile(ModelRef("x", "old"), 3)), Status.ORPHANED)
        widened = store.create_set(EmbeddingModelProfile(ModelRef("x", "wide"), 3))
        configured = [
            SMALL,
            OTHER,
            LEGACY,
            EmbeddingModelProfile(old.ref, 3),
            EmbeddingModelProfile(widened.ref, 8),
        ]
        steps = {
            str(step.profile.ref if step.profile else step.embedding_set.ref): step.action
            for step in EmbeddingSetReconciler(store, configured).plan()
        }
        assert steps == {
            str(ready.ref): ReconciliationAction.CATCH_UP,
            str(failed.ref): ReconciliationAction.RETRY,
            str(LEGACY.ref): ReconciliationAction.CREATE,
            str(old.ref): ReconciliationAction.REVIVE,
            str(widened.ref): ReconciliationAction.CONFLICT,
            str(orphan.ref): ReconciliationAction.ORPHAN,
        }

    def test_apply(self, kb):
        store = kb.embedding_sets
        store.update_status(store.create_set(OTHER), Status.FAILED, "boom")
        store.update_status(store.create_set(EmbeddingModelProfile(ModelRef("x", "gone"), 3)), Status.READY)
        store.update_status(store.create_set(EmbeddingModelProfile(ModelRef("x", "wide"), 3)), Status.READY)
        configured = [SMALL, OTHER, EmbeddingModelProfile(ModelRef("x", "wide"), 8)]
        targets = EmbeddingSetReconciler(store, configured).apply()
        assert [(str(t.embedding_set.ref), t.embedding_set.status) for t in targets] == [
            ("local:small", Status.BUILDING),
            ("local:other", Status.BUILDING),
        ]
        assert store.get_set(ModelRef("x", "gone")).status is Status.ORPHANED
        wide = store.get_set(ModelRef("x", "wide"))
        assert wide.status is Status.FAILED and "drop the set" in wide.error

    def test_a_configuration_change_never_deletes_a_set(self, kb):
        store = kb.embedding_sets
        store.create_set(SMALL)
        EmbeddingSetReconciler(store, []).apply()
        assert store.get_set(SMALL.ref).status is Status.ORPHANED
        EmbeddingSetReconciler(store, [SMALL]).apply()
        assert store.get_set(SMALL.ref).status is Status.BUILDING

    def test_a_set_that_cannot_be_created_does_not_stop_the_others(self, kb, monkeypatch, caplog):
        store = kb.embedding_sets
        create = store.create_set

        def create_set(profile, *args):
            if profile.ref == SMALL.ref:
                raise RuntimeError("too wide for this database")
            return create(profile, *args)

        monkeypatch.setattr(store, "create_set", create_set)
        with caplog.at_level(logging.ERROR):
            targets = EmbeddingSetReconciler(store, [SMALL, OTHER]).apply()
        assert [str(target.embedding_set.ref) for target in targets] == ["local:other"]
        assert "'local:small': create failed" in caplog.text


# -- builds ---------------------------------------------------------------------------------------------------------


def _builder(kb, client, settings=NO_WAIT, clock=None) -> EmbeddingSetBuilder:
    clock = clock or FakeClock()
    return EmbeddingSetBuilder(kb.embedding_sets, client, settings, clock=clock, sleep=clock.sleep)


class TestBuild:
    async def test_builds_every_chunk_in_batches(self, kb):
        _seed(kb, 5)
        client = ScriptedClient(SMALL)
        built = await _builder(kb, client).build(kb.embedding_sets.create_set(SMALL))
        assert built.status is Status.READY and built.error is None
        assert [len(batch) for batch in client.batches] == [2, 2, 1]
        assert kb.embedding_sets.progress(built) == EmbeddingSetProgress(total=5, embedded=5, pending=0, failed=0)

    async def test_resumes_without_re_embedding(self, kb):
        _seed(kb, 3)
        store = kb.embedding_sets
        embedding_set = store.create_set(SMALL)
        store.store_vectors(embedding_set, {"c0": [1.0, 0.0, 0.0], "c1": [1.0, 0.0, 0.0]})
        client = ScriptedClient(SMALL)
        await _builder(kb, client).build(embedding_set)
        assert client.batches == [["text 2"]]

    async def test_a_poison_chunk_fails_alone_and_the_set_is_degraded(self, kb):
        _seed(kb, 4)
        client = ScriptedClient(SMALL, poison={"text 1"})
        built = await _builder(kb, client).build(kb.embedding_sets.create_set(SMALL))
        assert built.status is Status.DEGRADED and built.searchable
        assert "1 chunk(s) failed" in built.error and "provider said no" in built.error
        progress = kb.embedding_sets.progress(built)
        assert (progress.embedded, progress.failed) == (3, 1)

    async def test_a_new_build_retries_failed_chunks(self, kb):
        _seed(kb, 2)
        embedding_set = kb.embedding_sets.create_set(SMALL)
        await _builder(kb, ScriptedClient(SMALL, poison={"text 0"})).build(embedding_set)
        rebuilt = await _builder(kb, ScriptedClient(SMALL)).build(kb.embedding_sets.require_set(SMALL.ref))
        assert rebuilt.status is Status.READY

    async def test_an_outage_stops_the_build_early(self, kb):
        _seed(kb, 40)
        client = ScriptedClient(SMALL, down=True)
        settings = BuildSettings(retry=RetryPolicy(attempts=1), abort_after_failed_batches=3)
        built = await _builder(kb, client, settings).build(kb.embedding_sets.create_set(SMALL))
        assert built.status is Status.FAILED and "provider said no" in built.error
        assert kb.embedding_sets.progress(built).pending == 34  # 3 batches of 2 failed, then it stopped

    async def test_a_wrong_width_fails_the_set_at_once(self, kb):
        _seed(kb, 4)
        client = ScriptedClient(SMALL, width=5)
        built = await _builder(kb, client).build(kb.embedding_sets.create_set(SMALL))
        assert built.status is Status.FAILED and "5-dimensional" in built.error
        assert len(client.batches) == 1

    async def test_rejected_credentials_fail_the_set_at_once(self, kb):
        _seed(kb, 4)

        class Unauthorized(ScriptedClient):
            def _is_authentication_error(self, exc):
                return True

        client = Unauthorized(SMALL, down=True)
        built = await _builder(kb, client).build(kb.embedding_sets.create_set(SMALL))
        assert built.status is Status.FAILED and "not authorized" in built.error
        assert len(client.batches) == 1  # neither retried nor split chunk by chunk

    async def test_catching_up_a_ready_set_keeps_it_searchable(self, kb):
        _seed(kb, 1)
        store = kb.embedding_sets
        ready = store.update_status(store.create_set(SMALL), Status.READY)
        built = await _builder(kb, ScriptedClient(SMALL)).build(ready)
        assert built.status is Status.READY and store.progress(built).embedded == 1

    async def test_batches_are_throttled(self, kb):
        _seed(kb, 4)
        clock = FakeClock()
        profile = EmbeddingModelProfile(SMALL.ref, 3, batch_size=2, max_batches_per_minute=6)
        await _builder(kb, ScriptedClient(profile), clock=clock).build(kb.embedding_sets.create_set(profile))
        assert clock.sleeps == [10.0]

    async def test_an_empty_knowledge_base_is_ready(self, kb):
        built = await _builder(kb, ScriptedClient(SMALL)).build(kb.embedding_sets.create_set(SMALL))
        assert built.status is Status.READY

    async def test_chunks_ingested_during_the_build_are_embedded_too(self, kb):
        _seed(kb, 2)

        class Ingesting(ScriptedClient):
            async def _embed(self, texts, purpose):
                if len(self.batches) == 0:
                    kb.conn.execute(
                        "INSERT INTO chunks (id, document_id, content, chunk_index) VALUES ('late', 'doc', 'late', 9)"
                    )
                    kb.conn.commit()
                return await super()._embed(texts, purpose)

        built = await _builder(kb, Ingesting(SMALL)).build(kb.embedding_sets.create_set(SMALL))
        assert built.status is Status.READY
        assert kb.embedding_sets.progress(built) == EmbeddingSetProgress(total=3, embedded=3, pending=0, failed=0)


# -- service --------------------------------------------------------------------------------------------------------


class _Configured(ConfiguredEmbeddingModels):
    def __init__(self, primary, *others):
        self._primary_profile, self._others = primary, others

    @property
    def primary(self):
        return self._primary_profile

    def profiles(self):
        return [self._primary_profile, *self._others]


def _service(kb, *profiles, clients=None) -> EmbeddingSetService:
    clients = clients or {}

    def factory(profile):
        if profile.ref in clients:
            return clients[profile.ref]
        return ScriptedClient(profile)

    return EmbeddingSetService(kb.embedding_sets, _Configured(*profiles), factory, NO_WAIT)


class TestService:
    async def test_first_synchronization_migrates_and_builds(self, kb):
        _seed(kb, 3, legacy=True)
        built = await _service(kb, LEGACY, SMALL).synchronize()
        assert [(str(s.ref), s.status) for s in built] == [
            ("bedrock:amazon.titan-embed-text-v1", Status.READY),
            ("local:small", Status.READY),
        ]
        reports = {str(r.embedding_set.ref): r for r in _service(kb, LEGACY, SMALL).reports()}
        assert reports["bedrock:amazon.titan-embed-text-v1"].primary
        assert reports["local:small"].configured and reports["local:small"].progress.embedded == 3

    async def test_only_one_runner_builds(self, kb):
        service = _service(kb, SMALL)
        with kb.embedding_sets.build_lock() as acquired:
            assert acquired
            assert await service.synchronize() is None
        assert kb.embedding_sets.list_sets() == []

    @pytest.mark.parametrize(
        "failure, stored_error",
        [
            (ConfigurationError("no key"), "no key"),
            # SDK text may name credentials or profiles: only the error type is kept.
            (BedrockClientError("Unable to locate credentials in profile secret"), "client (BedrockClientError)"),
        ],
    )
    async def test_a_model_without_a_client_fails_its_set_only(self, kb, failure, stored_error):
        _seed(kb, 1)

        def factory(profile):
            if profile.ref == OTHER.ref:
                raise failure
            return ScriptedClient(profile)

        service = EmbeddingSetService(kb.embedding_sets, _Configured(SMALL, OTHER), factory, NO_WAIT)
        built = {str(s.ref): s for s in await service.synchronize()}
        assert built["local:small"].status is Status.READY
        assert built["local:other"].status is Status.FAILED
        assert stored_error in built["local:other"].error and "secret" not in built["local:other"].error

    async def test_all_ready_needs_every_configured_set_ready(self, kb):
        _seed(kb, 2)
        assert await _service(kb, SMALL).synchronize() and _service(kb, SMALL).all_ready()
        # A changed document prefix conflicts with the built set: it fails and the pre-deploy check with it.
        prefixed = EmbeddingModelProfile(SMALL.ref, 3, batch_size=2, document_prefix="passage: ")
        service = _service(kb, prefixed)
        assert await service.synchronize() == []
        assert kb.embedding_sets.require_set(SMALL.ref).status is Status.FAILED
        assert "embedding settings" in kb.embedding_sets.require_set(SMALL.ref).error
        assert not service.all_ready()

    async def test_reports_show_the_live_build(self, kb):
        _seed(kb, 4)
        seen = []

        class Watching(ScriptedClient):
            async def _embed(self, texts, purpose):
                seen.append([r.build is not None for r in service.reports()])
                return await super()._embed(texts, purpose)

        service = _service(kb, SMALL, clients={SMALL.ref: Watching(SMALL)})
        await service.synchronize()
        assert seen[0] == [True] and not service.running
        assert service.reports()[0].build is None

    async def test_cancellation_leaves_the_set_resumable(self, kb):
        _seed(kb, 4)
        started = asyncio.Event()

        class Hanging(ScriptedClient):
            async def _embed(self, texts, purpose):
                started.set()
                await asyncio.Event().wait()

        task = asyncio.create_task(_service(kb, SMALL, clients={SMALL.ref: Hanging(SMALL)}).synchronize())
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert kb.embedding_sets.require_set(SMALL.ref).status is Status.BUILDING
        assert (await _service(kb, SMALL).synchronize())[0].status is Status.READY

    def test_drop_rules(self, kb):
        store = kb.embedding_sets
        service = _service(kb, SMALL)
        store.update_status(store.create_set(SMALL), Status.READY)
        with pytest.raises(EmbeddingSetInUseError, match="ready"):
            service.drop(SMALL.ref)
        with store.build_lock():
            with pytest.raises(EmbeddingSetBusyError):
                service.drop(SMALL.ref, force=True)
        assert service.drop(SMALL.ref, force=True).ref == SMALL.ref
        assert store.list_sets() == []


# -- admin API and CLI ----------------------------------------------------------------------------------------------


def _admin_client(service) -> TestClient:
    app = FastAPI()
    register_admin_error_handlers(app)

    async def require_admin():
        return SimpleNamespace(user_id="admin-1")

    register_admin_embedding_set_routes(app, prefix="/chat/admin", service=service, require_admin=require_admin)
    return TestClient(app)


class TestAdminRoutes:
    async def test_list(self, kb):
        _seed(kb, 2)
        service = _service(kb, SMALL)
        await service.synchronize()
        body = _admin_client(service).get("/chat/admin/kb/embedding-sets").json()
        assert body["running"] is False
        (entry,) = body["sets"]
        assert (entry["provider_id"], entry["model_id"], entry["status"], entry["searchable"]) == (
            "local",
            "small",
            "ready",
            True,
        )
        assert entry["chunks"] == {"total": 2, "embedded": 2, "pending": 0, "failed": 0}
        assert entry["configured"] and entry["primary"] and entry["build"] is None

    def test_delete(self, kb, caplog):
        store = kb.embedding_sets
        bedrock = store.update_status(store.create_set(LEGACY), Status.ORPHANED)
        store.update_status(store.create_set(SMALL), Status.READY)
        client = _admin_client(_service(kb, SMALL))
        assert client.delete("/chat/admin/kb/embedding-sets/local/small").status_code == 409
        with caplog.at_level(logging.INFO, logger="bedrock.audit"):
            response = client.delete(f"/chat/admin/kb/embedding-sets/bedrock/{bedrock.ref.model_id}")
        assert response.status_code == 204
        assert "kb.embedding_set.delete" in caplog.text
        assert client.delete("/chat/admin/kb/embedding-sets/bedrock/nope").json()["code"] == "not_found"
        assert client.delete("/chat/admin/kb/embedding-sets/local/small?force=true").status_code == 204


def test_cli_drop_needs_a_provider_qualified_name(caplog):
    with caplog.at_level(logging.ERROR):
        assert kb_embedding_sets_drop("amazon.titan-embed-text-v1") is False
    assert "<provider_id>:<model_id>" in caplog.text
