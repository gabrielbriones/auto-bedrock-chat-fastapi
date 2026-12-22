"""Which embedding models the knowledge base keeps an embedding set for."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from ..providers.base import EmbeddingModelProfile, ProviderConfig
from ..providers.registry import ModelLike, ProviderRegistry, active_provider_configs, get_provider_registry


class ConfiguredEmbeddingModels:
    """The embedding models of the configuration: ``KB_EMBEDDING_MODEL`` (the primary) and every model a provider
    entry declares under ``embedding_models``. Each gets an embedding set; the reconciliation compares these with
    the sets that exist.
    """

    def __init__(self, registry: ProviderRegistry, provider_configs: Sequence[ProviderConfig], primary: ModelLike):
        self._registry = registry
        self._provider_configs = provider_configs
        self._primary = primary

    @classmethod
    def from_config(cls, config: Any) -> ConfiguredEmbeddingModels:
        """From a ``ChatConfig`` and the configured provider list."""
        return cls(get_provider_registry(config), active_provider_configs(), config.kb_embedding_model)

    @property
    def primary(self) -> EmbeddingModelProfile:
        """The profile of ``KB_EMBEDDING_MODEL``."""
        return self._registry.require_embedding_profile(self._primary)

    def profiles(self) -> list[EmbeddingModelProfile]:
        """Every configured embedding model, the primary first, each once."""
        primary = self.primary
        profiles = {primary.ref: primary}
        for config in self._provider_configs:
            for declared in config.embedding_models:
                if declared.ref not in profiles:
                    profiles[declared.ref] = self._registry.require_embedding_profile(declared.ref)
        return list(profiles.values())
