"""Embedding models shipped with each provider type.

A provider entry's ``embedding_models:`` adds to this catalog (a new id) or overrides it (the fields it sets).
``openai_compatible`` has no packaged models: what a gateway serves is only known from its entry.
"""

from __future__ import annotations

from typing import Any

from .base import EmbeddingModelProfile, ModelRef

_PACKAGED: dict[str, dict[str, dict[str, Any]]] = {
    "bedrock": {
        "amazon.titan-embed-text-v1": {"name": "Titan Text Embeddings", "dimensions": 1536, "max_input_tokens": 8192},
        "amazon.titan-embed-text-v2:0": {
            "name": "Titan Text Embeddings V2",
            "dimensions": 1024,
            "max_input_tokens": 8192,
            "request_dimensions": True,
        },
        "cohere.embed-english-v3": {"name": "Cohere Embed English", "dimensions": 1024, "max_input_tokens": 512},
        "cohere.embed-multilingual-v3": {
            "name": "Cohere Embed Multilingual",
            "dimensions": 1024,
            "max_input_tokens": 512,
        },
    },
    "openai": {
        "text-embedding-3-small": {
            "dimensions": 1536,
            "max_input_tokens": 8191,
            "batch_size": 256,
            "request_dimensions": True,
        },
        "text-embedding-3-large": {
            "dimensions": 3072,
            "max_input_tokens": 8191,
            "batch_size": 256,
            "request_dimensions": True,
        },
        "text-embedding-ada-002": {"dimensions": 1536, "max_input_tokens": 8191, "batch_size": 256},
    },
}

# Bedrock embeds one text per request; this is how many requests run concurrently.
_DEFAULT_BATCH_SIZE = {"bedrock": 25}


def _profile(provider_type: str, ref: ModelRef, values: dict[str, Any]) -> EmbeddingModelProfile:
    defaults = {"batch_size": _DEFAULT_BATCH_SIZE[provider_type]} if provider_type in _DEFAULT_BATCH_SIZE else {}
    return EmbeddingModelProfile(ref=ref, **(defaults | values))


def packaged_embedding_profile(provider_type: str, provider_id: str, model_id: str) -> EmbeddingModelProfile | None:
    """The packaged profile of ``model_id`` for a provider of ``provider_type``, or ``None``."""
    values = _PACKAGED.get(provider_type, {}).get(model_id)
    return None if values is None else _profile(provider_type, ModelRef(provider_id, model_id), values)


def packaged_embedding_profiles(provider_type: str, provider_id: str) -> tuple[EmbeddingModelProfile, ...]:
    """Every packaged profile for a provider of ``provider_type``."""
    models = _PACKAGED.get(provider_type, {})
    return tuple(
        _profile(provider_type, ModelRef(provider_id, model_id), models[model_id]) for model_id in sorted(models)
    )
