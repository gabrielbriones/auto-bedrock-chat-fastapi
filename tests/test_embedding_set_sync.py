"""XMGPLAT-12428 -- the embedding-set service (migrate, reconcile and build under one lock) and its admin and CLI
surfaces."""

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
from autolangchat.embeddings.configuration import ConfiguredEmbeddingModels
from autolangchat.embeddings.service import EmbeddingSetService
from autolangchat.exceptions import (
    BedrockClientError,
    ConfigurationError,
    EmbeddingSetBusyError,
    EmbeddingSetInUseError,
)
from autolangchat.providers import EmbeddingModelProfile
from tests.embedding_set_helpers import LEGACY, NO_WAIT, OTHER, SMALL, ScriptedClient, Status, seed, sqlite_kb


@pytest.fixture
def kb(tmp_path):
    yield from sqlite_kb(tmp_path)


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
        seed(kb, 3, legacy=True)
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
        seed(kb, 1)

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
        seed(kb, 2)
        assert await _service(kb, SMALL).synchronize() and _service(kb, SMALL).all_ready()
        # A changed document prefix conflicts with the built set: it fails and the pre-deploy check with it.
        prefixed = EmbeddingModelProfile(SMALL.ref, 3, batch_size=2, document_prefix="passage: ")
        service = _service(kb, prefixed)
        assert await service.synchronize() == []
        assert kb.embedding_sets.require_set(SMALL.ref).status is Status.FAILED
        assert "embedding settings" in kb.embedding_sets.require_set(SMALL.ref).error
        assert not service.all_ready()

    async def test_reports_show_the_live_build(self, kb):
        seed(kb, 4)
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
        seed(kb, 4)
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
        seed(kb, 2)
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
