"""XMGPLAT-12428 -- embedding sets end to end: configuration, the real OpenAI-compatible adapter over HTTP, a SQLite
knowledge base, reconciliation and builds through :class:`EmbeddingSetService`."""

from __future__ import annotations

import json

import pytest

from autolangchat.config import ChatConfig
from autolangchat.db.kb_sqlite import SQLiteKBStore
from autolangchat.embeddings import EmbeddingSetStatus
from autolangchat.embeddings.service import EmbeddingSetService
from autolangchat.providers import ModelRef, clear_provider_config_cache
from tests.fake_openai_server import Failure, FakeOpenAIServer

KEY = "sk-fake-gateway-key-0123456789"


@pytest.fixture
def server():
    fake = FakeOpenAIServer().start()
    fake.require_key = KEY
    yield fake
    fake.stop()


@pytest.fixture
def configure(server, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)  # keeps the repo's .env.test out of the way
    monkeypatch.setenv("GATEWAY_KEY", KEY)
    monkeypatch.delenv("AUTOCHAT_PROVIDERS_FILE", raising=False)

    def apply(embedding_models: list[dict], kb_model: str = "local:e5") -> ChatConfig:
        entry = {
            "id": "local",
            "type": "openai_compatible",
            "base_url": server.base_url,
            "credential_ref": "env:GATEWAY_KEY",
            "default": True,
            "default_model": "llama",
            "max_retries": 0,
            "models": [{"id": "llama"}],
            "embedding_models": embedding_models,
        }
        monkeypatch.setenv("AUTOCHAT_PROVIDERS", json.dumps([entry]))
        monkeypatch.setenv("KB_EMBEDDING_MODEL", kb_model)
        clear_provider_config_cache()
        return ChatConfig()

    yield apply
    clear_provider_config_cache()


@pytest.fixture
def kb(tmp_path):
    store = SQLiteKBStore(str(tmp_path / "kb.db"))
    store.add_document("doc", "content")
    for index in range(5):
        store.add_chunk(f"c{index}", "doc", f"text {index}", [0.5] * 1536, index)
    yield store
    store.close()


E5 = {"id": "e5", "dimensions": 4, "batch_size": 2, "document_prefix": "passage: "}


async def test_sets_are_built_through_the_gateway(configure, server, kb):
    config = configure([E5, {"id": "bge", "dimensions": 8, "request_dimensions": True}])
    built = await EmbeddingSetService.from_config(config, kb).synchronize()

    assert [(str(s.ref), s.status) for s in built] == [
        ("local:e5", EmbeddingSetStatus.READY),
        ("local:bge", EmbeddingSetStatus.READY),
    ]
    e5_requests = [r["body"] for r in server.embedding_requests() if r["body"]["model"] == "e5"]
    assert [body["input"] for body in e5_requests] == [
        ["passage: text 0", "passage: text 1"],
        ["passage: text 2", "passage: text 3"],
        ["passage: text 4"],
    ]
    assert all("dimensions" not in body for body in e5_requests)
    assert {r["body"].get("dimensions") for r in server.embedding_requests() if r["body"]["model"] == "bge"} == {8}
    assert all(r["headers"]["authorization"] == f"Bearer {KEY}" for r in server.embedding_requests())


async def test_a_removed_model_is_orphaned_and_a_rejected_key_fails_the_set(configure, server, kb):
    await EmbeddingSetService.from_config(configure([E5, {"id": "bge", "dimensions": 8}]), kb).synchronize()

    server.embeddings_failure = Failure(401, f"Incorrect API key provided: {KEY}")
    kb.add_chunk("c9", "doc", "new text", [0.5] * 1536, 9)
    sent = len(server.embedding_requests())
    built = await EmbeddingSetService.from_config(configure([E5]), kb).synchronize()

    (e5,) = built
    # A rejected key fails every request: the set fails at once instead of trying each chunk.
    assert e5.status is EmbeddingSetStatus.FAILED and KEY not in e5.error
    assert len(server.embedding_requests()) == sent + 1
    assert kb.embedding_sets.get_set(ModelRef("local", "bge")).status is EmbeddingSetStatus.ORPHANED
