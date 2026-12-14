"""``model_catalog`` over the socket: the configured providers and the models selectable on one."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from autolangchat.config import ChatConfig
from autolangchat.providers import clear_provider_config_cache
from autolangchat.websocket_handler import WebSocketChatHandler

BEDROCK = {
    "id": "bedrock",
    "type": "bedrock",
    "label": "Amazon Bedrock",
    "region": "us-east-1",
    "default": True,
    "default_model": "us.anthropic.claude-sonnet-5",
}
OPENAI = {
    "id": "openai",
    "type": "openai",
    "label": "OpenAI",
    "credential_ref": "env:XMG_OPENAI_KEY",
    "default_model": "gpt-4o",
}
LOCAL = {
    "id": "local",
    "type": "openai_compatible",
    "label": "Local",
    "base_url": "http://localhost:8000/v1",
    "default_model": "llama",
    "models": [{"id": "llama", "name": "Llama", "family": "meta", "max_input_tokens": 8192}, {"id": "mistral"}],
}


@pytest.fixture
def handler(monkeypatch, tmp_path):
    pytest.importorskip("langchain_openai")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("XMG_OPENAI_KEY", "sk-test")
    monkeypatch.delenv("AUTOCHAT_PROVIDERS_FILE", raising=False)
    monkeypatch.setenv("AUTOCHAT_PROVIDERS", json.dumps([BEDROCK, OPENAI, LOCAL]))
    clear_provider_config_cache()
    session = SimpleNamespace(session_id="session-1", user_id=None, credentials=None, auth_handler=None, metadata={})
    session_manager = MagicMock()
    session_manager.get_session = AsyncMock(return_value=session)
    yield WebSocketChatHandler(session_manager=session_manager, config=ChatConfig(), chat_graph=MagicMock())
    clear_provider_config_cache()


def _ask(handler, **data) -> dict:
    websocket = MagicMock()
    websocket.send_json = AsyncMock()
    asyncio.run(handler._dispatch(websocket, "model_catalog", {"type": "model_catalog", **data}))
    (frame,) = [call.args[0] for call in websocket.send_json.call_args_list]
    return frame


def test_without_a_provider_only_the_providers_are_listed(handler):
    frame = _ask(handler)

    assert frame["type"] == "model_catalog" and "models" not in frame and "error" not in frame
    assert frame["providers"] == [
        {"id": "bedrock", "label": "Amazon Bedrock", "default": True},
        {"id": "openai", "label": "OpenAI", "default": False},
        {"id": "local", "label": "Local", "default": False},
    ]


def test_the_models_of_a_provider_carry_the_key_a_model_override_accepts(handler):
    frame = _ask(handler, provider_id="openai")

    assert frame["provider_id"] == "openai"
    models = {model["id"]: model for model in frame["models"]}
    assert [model["id"] for model in frame["models"]] == sorted(models)
    assert models["gpt-4o"]["key"] == "openai:gpt-4o" and models["gpt-4o"]["max_output_tokens"] == 16384
    assert models["o3"]["reasoning"] is True and models["o3"]["supports_temperature"] is False
    assert "text-embedding-3-small" not in models
    for model in models.values():
        assert handler.config.validate_overrides({"model_id": model["key"]}) is not None


def test_a_declared_catalog_is_listed_as_declared(handler):
    frame = _ask(handler, provider_id="local")

    assert [(m["key"], m["name"], m["model_family"], m["max_input_tokens"]) for m in frame["models"]] == [
        ("local:llama", "Llama", "Meta", 8192),
        ("local:mistral", "mistral", "Other", None),
    ]


def test_the_default_providers_keys_are_bare(handler):
    models = _ask(handler, provider_id="bedrock")["models"]

    assert models and all(":" not in model["key"].split(".")[0] for model in models)
    assert "us.anthropic.claude-sonnet-5" in {model["key"] for model in models}


def test_discovery_narrows_the_listed_models_unless_it_would_leave_none(handler):
    handler.config.set_invocable_model_ids({"gpt-4o", "o3", "not-in-the-catalog"}, "openai")
    assert [m["id"] for m in _ask(handler, provider_id="openai")["models"]] == ["gpt-4o", "o3"]

    handler.config.set_invocable_model_ids({"nothing-matches"}, "openai")
    assert len(_ask(handler, provider_id="openai")["models"]) > 2


@pytest.mark.parametrize("provider_id", ["nope", 5, ["openai"]])
def test_an_unknown_provider_is_an_error_without_models(handler, provider_id):
    frame = _ask(handler, provider_id=provider_id)

    assert frame["error"]["code"] == "unknown_provider" and "models" not in frame
    assert len(frame["providers"]) == 3


def test_an_unauthenticated_socket_gets_nothing_when_tool_auth_is_required(handler):
    handler.config.require_tool_auth = True

    frame = _ask(handler, provider_id="openai")

    assert frame["error"]["code"] == "authentication_required"
    assert frame["providers"] == [] and "models" not in frame


def test_an_authenticated_socket_is_served_when_tool_auth_is_required(handler):
    handler.config.require_tool_auth = True
    session = handler.session_manager.get_session.return_value
    session.credentials = SimpleNamespace(get_auth_type_string=lambda: "bearer_token")

    frame = _ask(handler, provider_id="openai")

    assert "error" not in frame and frame["models"]
