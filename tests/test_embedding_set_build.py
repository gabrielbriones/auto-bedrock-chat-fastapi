"""XMGPLAT-12428 -- embedding-set reconciliation and resumable builds (retries, throttling, progress)."""

from __future__ import annotations

import logging

import pytest

from autolangchat.embeddings import EmbeddingSetProgress
from autolangchat.embeddings.build import BuildProgress, BuildSettings, EmbeddingSetBuilder, RateLimiter, RetryPolicy
from autolangchat.embeddings.reconciliation import EmbeddingSetReconciler, ReconciliationAction
from autolangchat.exceptions import ConfigurationError, EmbeddingDimensionError, EmbeddingError
from autolangchat.providers import EmbeddingModelProfile, ModelRef
from tests.embedding_set_helpers import (
    LEGACY,
    NO_WAIT,
    OTHER,
    SMALL,
    FakeClock,
    ScriptedClient,
    Status,
    seed,
    sqlite_kb,
)


@pytest.fixture
def kb(tmp_path):
    yield from sqlite_kb(tmp_path)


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
        seed(kb, 5)
        client = ScriptedClient(SMALL)
        built = await _builder(kb, client).build(kb.embedding_sets.create_set(SMALL))
        assert built.status is Status.READY and built.error is None
        assert [len(batch) for batch in client.batches] == [2, 2, 1]
        assert kb.embedding_sets.progress(built) == EmbeddingSetProgress(total=5, embedded=5, pending=0, failed=0)

    async def test_resumes_without_re_embedding(self, kb):
        seed(kb, 3)
        store = kb.embedding_sets
        embedding_set = store.create_set(SMALL)
        store.store_vectors(embedding_set, {"c0": [1.0, 0.0, 0.0], "c1": [1.0, 0.0, 0.0]})
        client = ScriptedClient(SMALL)
        await _builder(kb, client).build(embedding_set)
        assert client.batches == [["text 2"]]

    async def test_a_poison_chunk_fails_alone_and_the_set_is_degraded(self, kb):
        seed(kb, 4)
        client = ScriptedClient(SMALL, poison={"text 1"})
        built = await _builder(kb, client).build(kb.embedding_sets.create_set(SMALL))
        assert built.status is Status.DEGRADED and built.searchable
        assert "1 chunk(s) failed" in built.error and "provider said no" in built.error
        progress = kb.embedding_sets.progress(built)
        assert (progress.embedded, progress.failed) == (3, 1)

    async def test_a_new_build_retries_failed_chunks(self, kb):
        seed(kb, 2)
        embedding_set = kb.embedding_sets.create_set(SMALL)
        await _builder(kb, ScriptedClient(SMALL, poison={"text 0"})).build(embedding_set)
        rebuilt = await _builder(kb, ScriptedClient(SMALL)).build(kb.embedding_sets.require_set(SMALL.ref))
        assert rebuilt.status is Status.READY

    async def test_an_outage_stops_the_build_early(self, kb):
        seed(kb, 40)
        client = ScriptedClient(SMALL, down=True)
        settings = BuildSettings(retry=RetryPolicy(attempts=1), abort_after_failed_batches=3)
        built = await _builder(kb, client, settings).build(kb.embedding_sets.create_set(SMALL))
        assert built.status is Status.FAILED and "provider said no" in built.error
        assert kb.embedding_sets.progress(built).pending == 34  # 3 batches of 2 failed, then it stopped

    async def test_a_wrong_width_fails_the_set_at_once(self, kb):
        seed(kb, 4)
        client = ScriptedClient(SMALL, width=5)
        built = await _builder(kb, client).build(kb.embedding_sets.create_set(SMALL))
        assert built.status is Status.FAILED and "5-dimensional" in built.error
        assert len(client.batches) == 1

    async def test_rejected_credentials_fail_the_set_at_once(self, kb):
        seed(kb, 4)

        class Unauthorized(ScriptedClient):
            def _is_authentication_error(self, exc):
                return True

        client = Unauthorized(SMALL, down=True)
        built = await _builder(kb, client).build(kb.embedding_sets.create_set(SMALL))
        assert built.status is Status.FAILED and "not authorized" in built.error
        assert len(client.batches) == 1  # neither retried nor split chunk by chunk

    async def test_catching_up_a_ready_set_keeps_it_searchable(self, kb):
        seed(kb, 1)
        store = kb.embedding_sets
        ready = store.update_status(store.create_set(SMALL), Status.READY)
        built = await _builder(kb, ScriptedClient(SMALL)).build(ready)
        assert built.status is Status.READY and store.progress(built).embedded == 1

    async def test_batches_are_throttled(self, kb):
        seed(kb, 4)
        clock = FakeClock()
        profile = EmbeddingModelProfile(SMALL.ref, 3, batch_size=2, max_batches_per_minute=6)
        await _builder(kb, ScriptedClient(profile), clock=clock).build(kb.embedding_sets.create_set(profile))
        assert clock.sleeps == [10.0]

    async def test_an_empty_knowledge_base_is_ready(self, kb):
        built = await _builder(kb, ScriptedClient(SMALL)).build(kb.embedding_sets.create_set(SMALL))
        assert built.status is Status.READY

    async def test_chunks_ingested_during_the_build_are_embedded_too(self, kb):
        seed(kb, 2)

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
