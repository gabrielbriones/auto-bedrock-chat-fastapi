"""Provider registry: resolves model references to provider adapters."""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from typing import Any

from ..exceptions import ConfigurationError
from .base import (
    PROVIDER_ID_PATTERN,
    BaseModelProvider,
    ChatModelParams,
    ModelCapabilities,
    ModelProfile,
    ModelProvider,
    ModelRef,
    ProviderConfig,
)
from .loader import get_configured_providers

logger = logging.getLogger(__name__)

ProviderFactory = Callable[[ProviderConfig, Any], ModelProvider]
"""Builds an adapter from its declaration and the app settings (a ``ChatConfig``, or ``None``)."""

ModelLike = str | ModelRef

BEDROCK_PROVIDER_ID = "bedrock"

_PROVIDER_TYPES: dict[str, ProviderFactory] = {}


def register_provider_type(type_name: str, factory: ProviderFactory) -> None:
    """Make ``type_name`` usable as a :attr:`ProviderConfig.type`."""
    _PROVIDER_TYPES[type_name] = factory


def _bedrock_factory(config: ProviderConfig, settings: Any) -> ModelProvider:
    # Deferred: the Bedrock adapter imports config, which imports this package.
    from .bedrock import BedrockProvider

    return BedrockProvider(config, settings)


register_provider_type("bedrock", _bedrock_factory)


def _legacy_bedrock_configs() -> list[ProviderConfig]:
    """Bedrock entry used for lookups (capabilities, defaults) while no provider list is configured.

    It is never a usable provider: ``validate_config()`` fails startup without a configured list.
    """
    return [
        ProviderConfig(
            id=BEDROCK_PROVIDER_ID,
            type="bedrock",
            label="Amazon Bedrock",
            credential_ref="ambient",
            default=True,
        )
    ]


def active_provider_configs() -> list[ProviderConfig]:
    """The configured provider list (``AUTOCHAT_PROVIDERS_FILE`` / ``AUTOCHAT_PROVIDERS``), loaded once."""
    return get_configured_providers() or _legacy_bedrock_configs()


def default_provider_config() -> ProviderConfig:
    """The default entry of the active provider list: the ``default: true`` entry, else the first."""
    configs = active_provider_configs()
    default_id = _default_provider_id(configs)
    return next(config for config in configs if config.id == default_id)


_warned_unavailable: set[str] = set()


def _warn_unavailable(config: ProviderConfig) -> None:
    """Log once per provider id: the registry is rebuilt often, the problem is not new each time."""
    if config.id not in _warned_unavailable:
        _warned_unavailable.add(config.id)
        logger.warning(
            "LLM provider '%s' (type '%s') is unavailable: no adapter for that type is installed yet. "
            "The other providers keep working.",
            config.id,
            config.type,
        )


def _default_provider_id(configs: Sequence[ProviderConfig]) -> str:
    defaults = [config.id for config in configs if config.default]
    if len(defaults) > 1:
        raise ConfigurationError(f"Only one provider may be the default; got {defaults}")
    return defaults[0] if defaults else configs[0].id


def normalize_model_key(value: ModelLike, configs: Sequence[ProviderConfig] | None = None) -> str:
    """Canonical key for ``value`` (see :meth:`ModelRef.key`); needs no settings or adapters."""
    configs = configs or active_provider_configs()
    default_id = _default_provider_id(configs)
    ref = ModelRef.parse(value, default_provider_id=default_id, provider_ids={config.id for config in configs})
    return ref.key(default_id)


class UnavailableProvider(BaseModelProvider):
    """Placeholder for an entry whose provider type has no adapter: unusable, but it does not break the others."""

    available = False

    def __init__(self, config: ProviderConfig, available_types: Sequence[str]):
        super().__init__(config)
        self.type = config.type
        self._available_types = list(available_types)

    def _unavailable(self) -> ConfigurationError:
        return ConfigurationError(
            f"Provider '{self.id}' (type '{self.type}') is unavailable: no adapter for that type is installed yet "
            f"(available types: {self._available_types}). Use a model of another provider."
        )

    def build_chat_model(self, ref: ModelRef, params: ChatModelParams, tools: list[Any] | None = None) -> Any:
        raise self._unavailable()

    def build_embeddings(self, ref: ModelRef) -> Any:
        raise self._unavailable()

    def list_models(self) -> list[ModelProfile]:
        return []

    def capabilities(self, ref: ModelRef) -> ModelCapabilities:
        return ModelCapabilities()

    async def health(self, ref: ModelRef) -> None:
        raise self._unavailable()


class ProviderRegistry:
    """Adapters by provider id, plus the default provider for bare model ids."""

    def __init__(self, providers: Sequence[ModelProvider], default_id: str | None = None):
        if not providers:
            raise ConfigurationError("At least one LLM provider is required")
        self._providers: dict[str, ModelProvider] = {}
        for provider in providers:
            if not PROVIDER_ID_PATTERN.fullmatch(provider.id or ""):
                raise ConfigurationError(f"Invalid provider id {provider.id!r}; expected [a-z0-9][a-z0-9_-]*")
            if provider.id in self._providers:
                raise ConfigurationError(f"Duplicate provider id '{provider.id}'")
            self._providers[provider.id] = provider
        self._default_id = default_id or providers[0].id
        if self._default_id not in self._providers:
            raise ConfigurationError(f"Default provider '{self._default_id}' is not registered")

    @classmethod
    def from_configs(cls, configs: Sequence[ProviderConfig], settings: Any = None) -> "ProviderRegistry":
        """Build adapters with the factory registered for each entry's ``type``.

        An entry whose type has no adapter yet (e.g. ``openai`` before its adapter ships) does not break the
        others: it is registered as unavailable, with a warning, and fails clearly only when it is used. The
        default provider must be usable, because bare model ids belong to it.
        """
        if not configs:
            raise ConfigurationError("At least one LLM provider is required")
        default_id = _default_provider_id(configs)
        providers = []
        for config in configs:
            factory = _PROVIDER_TYPES.get(config.type)
            if factory is None:
                if config.id == default_id:
                    raise ConfigurationError(
                        f"The default provider '{config.id}' has type '{config.type}', which has no adapter yet "
                        f"(available: {sorted(_PROVIDER_TYPES)}). Make a provider of an available type the default."
                    )
                _warn_unavailable(config)
                providers.append(UnavailableProvider(config, sorted(_PROVIDER_TYPES)))
                continue
            providers.append(factory(config, settings))
        return cls(providers, default_id)

    @property
    def default_id(self) -> str:
        return self._default_id

    @property
    def default(self) -> ModelProvider:
        return self._providers[self._default_id]

    @property
    def ids(self) -> list[str]:
        return list(self._providers)

    def get(self, provider_id: str) -> ModelProvider:
        try:
            return self._providers[provider_id]
        except KeyError:
            raise ConfigurationError(f"Unknown provider '{provider_id}'") from None

    def describe(self) -> list[dict[str, str]]:
        """``id`` and ``label`` of every provider: the only provider details callers outside adapters see."""
        return [{"id": provider.id, "label": provider.label} for provider in self._providers.values()]

    def resolve(self, model: ModelLike) -> ModelRef:
        """``model`` as a :class:`ModelRef`; bare ids belong to the default provider."""
        return ModelRef.parse(model, default_provider_id=self._default_id, provider_ids=self._providers)

    def key(self, model: ModelLike) -> str:
        """Canonical string key of ``model`` (see :meth:`ModelRef.key`)."""
        return self.resolve(model).key(self._default_id)

    def provider_for(self, model: ModelLike) -> tuple[ModelProvider, ModelRef]:
        ref = self.resolve(model)
        return self.get(ref.provider_id), ref

    def capabilities(self, model: ModelLike) -> ModelCapabilities:
        provider, ref = self.provider_for(model)
        return provider.capabilities(ref)

    def build_chat_model(self, model: ModelLike, params: ChatModelParams, tools: list[Any] | None = None) -> Any:
        provider, ref = self.provider_for(model)
        return provider.build_chat_model(ref, params, tools)

    def build_embeddings(self, model: ModelLike) -> Any:
        provider, ref = self.provider_for(model)
        return provider.build_embeddings(ref)

    def require_embeddings(self, model: ModelLike) -> ModelRef:
        """``model`` as a :class:`ModelRef`, or a :class:`ConfigurationError` when its provider can't serve embeddings."""
        provider, ref = self.provider_for(model)
        if not provider.supports_embeddings:
            raise ConfigurationError(
                f"KB_EMBEDDING_MODEL '{model}' resolves to provider '{provider.id}' (type '{provider.type}'), "
                "which has no embeddings support. Embeddings are Bedrock-only for now: set KB_EMBEDDING_MODEL to "
                "'<bedrock provider id>:<model id>' (a bare id belongs to the default provider)."
            )
        return ref

    async def health(self, model: ModelLike) -> None:
        provider, ref = self.provider_for(model)
        await provider.health(ref)


def get_provider_registry(settings: Any = None) -> ProviderRegistry:
    """The registry for ``settings`` (a ``ChatConfig``, or ``None`` for capability lookups only).

    Built from the configured provider list (see :mod:`autolangchat.providers.loader`).
    Construction is cheap, so callers build it from the config they hold (which
    may carry per-turn overrides); the list itself is loaded once.
    """
    return ProviderRegistry.from_configs(active_provider_configs(), settings)


def capabilities_for(model: ModelLike | None, settings: Any = None) -> ModelCapabilities:
    """Capabilities of ``model`` from its provider; unknown-model defaults when ``model`` is empty."""
    if not model:
        return ModelCapabilities()
    return get_provider_registry(settings).capabilities(model)
