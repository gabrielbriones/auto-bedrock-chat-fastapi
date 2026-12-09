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
    "active_provider_configs",
    "capabilities_for",
    "clear_provider_config_cache",
    "default_provider_config",
    "get_configured_providers",
    "get_provider_registry",
    "load_provider_configs",
    "normalize_model_key",
    "parse_provider_configs",
    "register_provider_type",
    "require_configured_providers",
    "resolve_credential",
    "validate_provider_credentials",
]
