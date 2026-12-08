"""LLM provider layer: provider-neutral model references, adapter protocol and registry.

Adapters (e.g. :mod:`autolangchat.providers.bedrock`) are imported lazily by
the registry, so importing this package never pulls in ``autolangchat.config``.
"""

from .base import (
    BaseModelProvider,
    ChatModelParams,
    ModelCapabilities,
    ModelProfile,
    ModelProvider,
    ModelRef,
    ProviderConfig,
)
from .credentials import resolve_credential
from .registry import (
    BEDROCK_PROVIDER_ID,
    ProviderRegistry,
    capabilities_for,
    default_provider_configs,
    get_provider_registry,
    normalize_model_key,
    register_provider_type,
)

__all__ = [
    "BEDROCK_PROVIDER_ID",
    "BaseModelProvider",
    "ChatModelParams",
    "ModelCapabilities",
    "ModelProfile",
    "ModelProvider",
    "ModelRef",
    "ProviderConfig",
    "ProviderRegistry",
    "capabilities_for",
    "default_provider_configs",
    "get_provider_registry",
    "normalize_model_key",
    "register_provider_type",
    "resolve_credential",
]
