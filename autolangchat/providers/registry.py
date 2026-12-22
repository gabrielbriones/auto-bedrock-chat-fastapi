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
    EmbeddingModelProfile,
    ModelCapabilities,
    ModelProfile,
    ModelProvider,
    ModelRef,
    ProviderConfig,
    require_embedding_profile,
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


def _openai_factory(config: ProviderConfig, settings: Any) -> ModelProvider:
    # Deferred: the adapter needs the optional langchain-openai package only when such an entry is configured.
    from .openai import OpenAIProvider

    return OpenAIProvider(config, settings)


register_provider_type("openai", _openai_factory)
register_provider_type("openai_compatible", _openai_factory)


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


def default_provider_id(configs: Sequence[ProviderConfig] | None = None) -> str:
    """Id of the provider that bare model ids belong to; needs no settings or adapters."""
    return _default_provider_id(configs or active_provider_configs())


def provider_labels(configs: Sequence[ProviderConfig] | None = None) -> dict[str, str]:
    """Display label of every configured provider by id; ids not listed here (removed providers) have no label."""
    return {config.id: config.label or config.id for config in configs or active_provider_configs()}


def resolve_model_ref(value: ModelLike, configs: Sequence[ProviderConfig] | None = None) -> ModelRef:
    """``value`` as a :class:`ModelRef`; bare ids belong to the default provider. Needs no settings or adapters."""
    configs = configs or active_provider_configs()
    return ModelRef.parse(
        value, default_provider_id=_default_provider_id(configs), provider_ids={config.id for config in configs}
    )


def normalize_model_key(value: ModelLike, configs: Sequence[ProviderConfig] | None = None) -> str:
    """Canonical key for ``value`` (see :meth:`ModelRef.key`); needs no settings or adapters."""
    configs = configs or active_provider_configs()
    return resolve_model_ref(value, configs).key(_default_provider_id(configs))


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
    def from_configs(
        cls,
        configs: Sequence[ProviderConfig],
        settings: Any = None,
        *,
        require_usable_default: bool = True,
        warn_unavailable: bool = True,
    ) -> "ProviderRegistry":
        """Build adapters with the factory registered for each entry's ``type``.

        An entry whose type has no adapter yet (e.g. ``openai`` before its adapter ships) does not break the
        others: it is registered as unavailable, with a warning (unless ``warn_unavailable`` is ``False``), and
        fails clearly only when it is used. The default provider must be usable, because bare model ids belong
        to it, unless ``require_usable_default`` is ``False`` (model metadata lookups, which only need the
        catalogs).
        """
        if not configs:
            raise ConfigurationError("At least one LLM provider is required")
        default_id = _default_provider_id(configs)
        providers = []
        for config in configs:
            factory = _PROVIDER_TYPES.get(config.type)
            if factory is None:
                if config.id == default_id and require_usable_default:
                    raise ConfigurationError(
                        f"The default provider '{config.id}' has type '{config.type}', which has no adapter yet "
                        f"(available: {sorted(_PROVIDER_TYPES)}). Make a provider of an available type the default."
                    )
                if warn_unavailable:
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

    def list_models(self) -> list[ModelProfile]:
        """The catalogs of every provider; the same model id on two providers is two profiles."""
        return [profile for provider in self._providers.values() for profile in provider.list_models()]

    def find_profile(self, model: ModelLike) -> ModelProfile | None:
        """The catalog profile of ``model`` from its own provider, or ``None`` when it has none."""
        provider, ref = self.provider_for(model)
        return provider.get_profile(ref)

    def profile(self, model: ModelLike) -> ModelProfile:
        """The profile of ``model``; its provider's conservative defaults (``is_default=True``) when it has none."""
        provider, ref = self.provider_for(model)
        return provider.get_profile(ref) or provider.default_profile(ref)

    def accepts_model(self, model: ModelLike) -> bool:
        """Whether ``model`` belongs to the catalog of its own provider."""
        provider, ref = self.provider_for(model)
        return provider.accepts_model(ref)

    def catalog_label(self, model: ModelLike) -> str:
        """How errors name the catalog ``model`` is checked against (e.g. ``"Bedrock model profile"``)."""
        provider, _ref = self.provider_for(model)
        return getattr(provider, "catalog_label", f"model of provider '{provider.id}'")

    def warn_unprofiled_models(self, configs: Sequence[ProviderConfig]) -> list[str]:
        """Log a warning for each configured model whose provider has no profile for it; return their keys.

        Such a model still works, with the conservative defaults of :meth:`ModelProvider.default_profile`.
        """
        unprofiled: list[str] = []
        for config in configs:
            provider = self._providers.get(config.id)
            if provider is None or not getattr(provider, "available", True):
                continue
            values = [config.default_model, config.fallback_model, *config.available_models]
            for value in dict.fromkeys(value for value in values if value):
                ref = ModelRef.parse(value, default_provider_id=config.id, provider_ids=self._providers)
                owner = self._providers[ref.provider_id]
                if owner.get_profile(ref) is not None:
                    continue
                default = owner.default_profile(ref)
                unprofiled.append(str(ref))
                logger.warning(
                    "Model '%s' has no profile in the catalog of provider '%s'; using conservative defaults "
                    "(max_input_tokens=%s, max_output_tokens=%s, tool_calling=%s). Declare a profile for it to "
                    "get its real limits. See docs/wiki/configuration.md (Model profiles).",
                    ref.model_id,
                    ref.provider_id,
                    default.max_input_tokens,
                    default.max_output_tokens,
                    default.tool_calling,
                )
        return unprofiled

    def build_chat_model(self, model: ModelLike, params: ChatModelParams, tools: list[Any] | None = None) -> Any:
        provider, ref = self.provider_for(model)
        return provider.build_chat_model(ref, params, tools)

    def build_embeddings(self, model: ModelLike) -> Any:
        provider, ref = self.provider_for(model)
        return provider.build_embeddings(ref)

    def embedding_profile(self, model: ModelLike) -> EmbeddingModelProfile | None:
        """The embedding profile of ``model`` from its own provider; ``None`` when it can't embed with it."""
        provider, ref = self.provider_for(model)
        return provider.embedding_profile(ref)

    def list_embedding_models(self) -> list[EmbeddingModelProfile]:
        """The embedding models of every provider."""
        return [profile for provider in self._providers.values() for profile in provider.list_embedding_models()]

    def require_embeddings(self, model: ModelLike) -> ModelRef:
        """``model`` as a :class:`ModelRef`, or a :class:`ConfigurationError` when its provider can't embed with it."""
        return self.require_embedding_profile(model).ref

    def require_embedding_profile(self, model: ModelLike) -> EmbeddingModelProfile:
        """The embedding profile of ``model``, or a :class:`ConfigurationError` when its provider can't embed with it."""
        return require_embedding_profile(*self.provider_for(model))

    async def health(self, model: ModelLike) -> None:
        provider, ref = self.provider_for(model)
        await provider.health(ref)

    def redact_error(self, model: ModelLike, exc: BaseException) -> str:
        """``exc`` from a call to ``model`` as text without the provider's credentials."""
        try:
            provider, _ref = self.provider_for(model)
        except ValueError:
            return str(exc)
        return provider.redact_error(exc)


def get_provider_registry(settings: Any = None) -> ProviderRegistry:
    """The registry for ``settings`` (a ``ChatConfig``, or ``None`` for capability lookups only).

    Built from the configured provider list (see :mod:`autolangchat.providers.loader`).
    Construction is cheap, so callers build it from the config they hold (which
    may carry per-turn overrides); the list itself is loaded once.
    """
    return ProviderRegistry.from_configs(active_provider_configs(), settings)


def get_catalog_registry(settings: Any = None) -> ProviderRegistry:
    """Like :func:`get_provider_registry`, for model metadata only: an unusable default provider is tolerated."""
    return ProviderRegistry.from_configs(
        active_provider_configs(), settings, require_usable_default=False, warn_unavailable=False
    )


def capabilities_for(model: ModelLike | None, settings: Any = None) -> ModelCapabilities:
    """Capabilities of ``model`` from its provider; unknown-model defaults when ``model`` is empty."""
    if not model:
        return ModelCapabilities()
    return get_provider_registry(settings).capabilities(model)


def profile_for(model: ModelLike, settings: Any = None) -> ModelProfile:
    """Profile of ``model`` from its own provider, or that provider's conservative defaults."""
    return get_catalog_registry(settings).profile(model)


def find_profile_for(model: ModelLike | None, settings: Any = None) -> ModelProfile | None:
    """Catalog profile of ``model`` from its own provider; ``None`` when unknown or ``model`` is empty."""
    if not model:
        return None
    return get_catalog_registry(settings).find_profile(model)


def model_is_cataloged(model: ModelLike) -> bool:
    """Whether ``model`` is accepted by its own provider's catalog; ``False`` for a malformed reference."""
    try:
        return get_catalog_registry().accepts_model(model)
    except ValueError:
        return False
