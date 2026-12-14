"""Test helper: a Bedrock default provider plus an OpenAI-compatible one (the real adapter, inline catalog).

The ``local`` entry points at an unreachable URL unless a test passes its own
(e.g. a :class:`tests.fake_openai_server.FakeOpenAIServer`). The ``openai``
type is unregistered for the test, so that entry stands for an unavailable provider.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

import pytest

from autolangchat.providers import clear_provider_config_cache
from autolangchat.providers.registry import _PROVIDER_TYPES

SONNET = "us.anthropic.claude-sonnet-5"
HAIKU = "us.anthropic.claude-haiku-4-5-20251001-v1:0"
QWEN = "qwen3-coder"
QWEN_SMALL = "qwen3-small"
LOCAL_KEY = "s3cret-local-key"

BEDROCK = {
    "id": "bedrock",
    "type": "bedrock",
    "label": "Amazon Bedrock",
    "region": "us-east-1",
    "default_model": SONNET,
    "fallback_model": HAIKU,
    "default": True,
}
LOCAL = {
    "id": "local",
    "type": "openai_compatible",
    "label": "Local gateway",
    "base_url": "http://gateway.internal:8000/v1",
    "credential_ref": "env:XMG_LOCAL_KEY",
    "headers": {"X-Tenant": "tenant-7"},
    "default_model": QWEN,
    "fallback_model": QWEN_SMALL,
    "max_retries": 0,
    "available_models": [QWEN, QWEN_SMALL],
    "models": [
        {"id": QWEN, "name": "Qwen3 Coder", "family": "qwen", "max_output_tokens": 8_192},
        {"id": QWEN_SMALL, "name": "Qwen3 Small", "family": "qwen", "max_output_tokens": 4_096},
        {"id": "qwen3-embed", "name": "Qwen3 Embed", "family": "qwen", "tool_calling": False},
    ],
}
OPENAI = {
    "id": "openai",
    "type": "openai",
    "label": "OpenAI",
    "credential_ref": "env:XMG_LOCAL_KEY",
    "default_model": "gpt-5",
}


def install_providers(monkeypatch: pytest.MonkeyPatch, *entries: dict[str, Any]) -> Iterator[None]:
    """Configure ``entries`` (default: Bedrock, local, OpenAI) for one test; use as a generator fixture body."""
    monkeypatch.delenv("AUTOCHAT_PROVIDERS_FILE", raising=False)
    monkeypatch.setenv("XMG_LOCAL_KEY", LOCAL_KEY)
    monkeypatch.setenv("AUTOCHAT_PROVIDERS", json.dumps(list(entries or (BEDROCK, LOCAL, OPENAI))))
    original = dict(_PROVIDER_TYPES)
    _PROVIDER_TYPES.pop("openai", None)
    clear_provider_config_cache()
    yield
    _PROVIDER_TYPES.clear()
    _PROVIDER_TYPES.update(original)
    clear_provider_config_cache()
