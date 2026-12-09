"""Test helper: provider-list settings, which replace the removed global model variables.

``AUTOCHAT_MODEL_ID`` and friends no longer exist; the default model, fallback
model, model list and region come from the default provider entry.
"""

from __future__ import annotations

import json
from typing import Any

DEFAULT_TEST_MODEL = "us.anthropic.claude-sonnet-5"


def provider_entry(
    default_model: str = DEFAULT_TEST_MODEL,
    *,
    fallback_model: str | None = None,
    available_models: list[str] | None = None,
    default_region: str | None = None,
    region: str = "us-east-1",
    provider_id: str = "bedrock",
    **extra: Any,
) -> dict[str, Any]:
    """A Bedrock provider entry with only the given optional fields set."""
    entry: dict[str, Any] = {
        "id": provider_id,
        "type": "bedrock",
        "label": "Amazon Bedrock",
        "region": region,
        "default_model": default_model,
        "default": True,
    }
    optional = {
        "fallback_model": fallback_model,
        "available_models": available_models,
        "default_region": default_region,
    }
    entry.update({key: value for key, value in optional.items() if value is not None})
    entry.update(extra)
    return entry


def provider_env(default_model: str = DEFAULT_TEST_MODEL, **entry_fields: Any) -> dict[str, str]:
    """``{"AUTOCHAT_PROVIDERS": ...}`` for a single Bedrock provider (see :func:`provider_entry`)."""
    return {"AUTOCHAT_PROVIDERS": json.dumps([provider_entry(default_model, **entry_fields)])}
