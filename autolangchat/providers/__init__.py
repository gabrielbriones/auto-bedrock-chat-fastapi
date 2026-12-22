"""LLM provider layer: provider-neutral model references, adapter protocol and registry.

Adapters (e.g. :mod:`autolangchat.providers.bedrock`) are imported lazily by
the registry, so importing this package never pulls in ``autolangchat.config``.
"""

from .base import (
    BaseModelProvider,
    ChatModelParams,
    EmbeddingModelProfile,
    ModelCapabilities,
    ModelPricing,
    ModelProfile,
    ModelProvider,
    ModelRef,
    ProviderConfig,
    ResponseInfo,
)
from .credentials import resolve_credential
from .loader import (
    clear_provider_config_cache,
    get_configured_providers,
    load_provider_configs,
    parse_provider_configs,
    require_configured_providers,
    validate_provider_credentials,
)
from .registry import (
    BEDROCK_PROVIDER_ID,
    ProviderRegistry,
    active_provider_configs,
    capabilities_for,
    default_provider_config,
    find_profile_for,
    get_catalog_registry,
    get_provider_registry,
    model_is_cataloged,
    normalize_model_key,
    profile_for,
    register_provider_type,
)

__all__ = [
    "BEDROCK_PROVIDER_ID",
    "BaseModelProvider",
    "ChatModelParams",
    "EmbeddingModelProfile",
    "ModelCapabilities",
    "ModelPricing",
    "ModelProfile",
    "ModelProvider",
    "ModelRef",
    "ProviderConfig",
    "ProviderRegistry",
    "ResponseInfo",
    "active_provider_configs",
    "capabilities_for",
    "clear_provider_config_cache",
    "default_provider_config",
    "find_profile_for",
    "get_catalog_registry",
    "get_configured_providers",
    "get_provider_registry",
    "load_provider_configs",
    "model_is_cataloged",
    "normalize_model_key",
    "parse_provider_configs",
    "profile_for",
    "register_provider_type",
    "require_configured_providers",
    "resolve_credential",
    "validate_provider_credentials",
]
