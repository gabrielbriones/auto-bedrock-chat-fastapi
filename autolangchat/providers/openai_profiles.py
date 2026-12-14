"""The OpenAI model profile table shipped with langchain-openai (>= 1.1.0).

Part of the OpenAI adapter and the only module that imports ``langchain_openai.data._profiles``. Everything else
reads model metadata through the provider's catalog (:meth:`~autolangchat.providers.base.ModelProvider.get_profile`).
The table is the catalog of the upstream ``openai`` provider type; refreshing it means bumping the locked
``langchain-openai``.
"""

from __future__ import annotations

import functools
from typing import Any

from ..exceptions import ConfigurationError
from .base import ModelProfile, ModelRef

FAMILY = "openai"


@functools.lru_cache(maxsize=1)
def _raw_profiles() -> dict[str, dict[str, Any]]:
    try:
        from langchain_openai.data._profiles import _PROFILES
    except ImportError as exc:
        raise ConfigurationError(
            "langchain-openai >= 1.1.0 is required for the OpenAI model catalog. "
            "Install it with: pip install autolangchat[openai]"
        ) from exc
    return _PROFILES


def _is_chat_model(model_id: str, data: dict[str, Any]) -> bool:
    """Whether the entry is a text chat model.

    The table also holds embeddings, image and realtime (audio) models, and stubs that carry only an augmentation
    (an alias or a Responses-API-only model with no name, output modalities or output limit); none of them can be
    served by the chat completions call the adapter makes.
    """
    return bool(
        data.get("text_outputs")
        and not data.get("image_outputs")
        and not data.get("audio_outputs")
        and data.get("max_input_tokens")
        and "embedding" not in model_id
    )


def _profile(provider_id: str, model_id: str, data: dict[str, Any]) -> ModelProfile:
    reasoning = bool(data.get("reasoning_output"))
    # Reasoning models are used without ``reasoning_effort``, where they reject ``temperature`` and ``top_p``
    # (the table says ``temperature: true`` for some that only accept it with the effort set to ``none``). The table
    # has no ``top_p`` flag, so it follows ``temperature``.
    sampling = bool(data.get("temperature")) and not reasoning
    return ModelProfile(
        ref=ModelRef(provider_id, model_id),
        name=data.get("name") or model_id,
        family=FAMILY,
        max_input_tokens=data.get("max_input_tokens") or None,
        max_output_tokens=data.get("max_output_tokens") or None,
        supports_temperature=sampling,
        supports_top_p=sampling,
        tool_calling=bool(data.get("tool_calling")),
        reasoning=reasoning,
    )


def openai_catalog(provider_id: str) -> tuple[ModelProfile, ...]:
    """Profiles of the chat models in langchain-openai's table, for the provider ``provider_id``, sorted by id."""
    return tuple(
        _profile(provider_id, model_id, data)
        for model_id, data in sorted(_raw_profiles().items())
        if _is_chat_model(model_id, data)
    )
