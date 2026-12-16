"""Per-turn provider selection: which (provider, model) pair a chat turn runs on.

A model is identified by its provider and its id (:class:`ModelRef`). ``config_overrides``
may name a ``provider``, a ``model_id``, or both; :func:`resolve_selection` applies the
pairing rules. The other helpers say whether a provider or model can be selected and
scope the secondary models of a turn (fallback, titler, summarizer) to the turn's
provider. Model ids returned here are canonical keys (see :meth:`ModelRef.key`).

Lookups go through :mod:`.registry` at call time, so they follow the configured
provider list.
"""

from __future__ import annotations

from typing import Any

from . import registry as _registry
from .base import PROVIDER_ID_PATTERN, ModelRef, ProviderConfig


def _configs() -> dict[str, ProviderConfig]:
    return {config.id: config for config in _registry.active_provider_configs()}


def provider_of(model_id: Any) -> str:
    """Provider id of ``model_id``.

    A ``provider_id:`` prefix counts even when that provider is no longer
    configured, so a model of a removed provider is never mistaken for one of
    the default provider. Bare and unparseable ids belong to the default provider.
    """
    if isinstance(model_id, ModelRef):
        return model_id.provider_id
    text = model_id.strip() if isinstance(model_id, str) else ""
    prefix, separator, rest = text.partition(":")
    if separator and rest.strip() and PROVIDER_ID_PATTERN.fullmatch(prefix):
        if prefix in _configs() or not _default_provider_declares(text):
            return prefix
    return _registry.default_provider_id()


def _default_provider_declares(model_id: str) -> bool:
    """Whether the default provider's entry lists ``model_id`` itself, e.g. an Ollama-style ``qwen3:8b``."""
    config = _configs().get(_registry.default_provider_id())
    if config is None:
        return False
    declared = {config.default_model, config.fallback_model, *config.available_models}
    declared.update(profile.ref.model_id for profile in config.models)
    return model_id in declared


def _key(model_id: str, provider_id: str) -> str:
    """Canonical key of ``model_id``, a bare id belonging to ``provider_id``."""
    ref = ModelRef.parse(model_id, default_provider_id=provider_id, provider_ids=_configs())
    return ref.key(_registry.default_provider_id())


def provider_unavailable_reason(provider_id: Any, settings: Any = None) -> str | None:
    """Why ``provider_id`` can't be selected (not configured, or no adapter for its type); ``None`` when it can."""
    if not isinstance(provider_id, str) or provider_id not in _configs():
        return f"provider '{provider_id}' is not a configured provider"
    if not getattr(_registry.get_catalog_registry(settings).get(provider_id), "available", True):
        return f"provider '{provider_id}' is unavailable"
    return None


def model_unavailable_reason(model_id: Any, settings: Any = None) -> str | None:
    """Why ``model_id`` can't be selected (its provider can't be, or its catalog lacks it); ``None`` when it can."""
    if not isinstance(model_id, str) or not model_id.strip():
        return "model_id must be a non-empty string"
    provider_id = provider_of(model_id)
    reason = provider_unavailable_reason(provider_id, settings)
    if reason:
        return reason
    if not _registry.model_is_cataloged(model_id):
        bare_id = _registry.resolve_model_ref(model_id).model_id
        return f"model_id '{bare_id}' is not available on provider '{provider_id}'"
    return None


def provider_default_model(provider_id: str, settings: Any = None) -> str:
    """Model a turn runs when only ``provider_id`` is selected.

    The default provider runs the configured ``model_id`` of ``settings``;
    other providers their entry's ``default_model``.
    """
    if provider_id == _registry.default_provider_id() and getattr(settings, "model_id", None):
        return settings.model_id
    return _key(_configs()[provider_id].default_model, provider_id)


def _pair_error(provider_id: str, model_id: Any) -> str | None:
    if not isinstance(model_id, str) or not model_id.strip():
        return "model_id must be a non-empty string"
    try:
        key = _key(model_id, provider_id)
    except ValueError as exc:
        return str(exc)
    owner = provider_of(key)
    if owner != provider_id:
        return f"model_id '{model_id}' belongs to provider '{owner}', not to the selected provider '{provider_id}'"
    if not _registry.model_is_cataloged(key):
        return f"model_id '{model_id}' is not available on provider '{provider_id}'"
    return None


def resolve_selection(
    overrides: dict[str, Any], current_model_id: str, settings: Any = None
) -> tuple[dict[str, Any], list[str]]:
    """Apply the (provider, model) pairing rules to ``overrides``.

    - ``provider`` must be configured and available, and a ``model_id`` sent
      with it must be a model of that provider's catalog (a bare id belongs to
      it). Otherwise both are rejected and the turn keeps its current model.
    - Only ``provider``: that provider's default model is selected (re-selecting
      the provider of ``current_model_id`` keeps the current model).
    - Only ``model_id``: a bare id belongs to the provider of ``current_model_id``;
      its catalog check is left to the caller.

    Returns the updated copy (``model_id`` as a canonical key) and the rejection reasons.
    """
    if "provider" not in overrides and "model_id" not in overrides:
        return overrides, []
    overrides = dict(overrides)
    model_id = overrides.get("model_id")
    current_provider = provider_of(current_model_id)
    if provider_unavailable_reason(current_provider, settings):
        # A stale selection falls back to the default provider (see the websocket handler).
        current_provider = _registry.default_provider_id()

    if "provider" not in overrides:
        if isinstance(model_id, str) and model_id.strip():
            try:
                key = _key(model_id, current_provider)
            except ValueError:
                return overrides, []  # reported by the caller's model_id check
            reason = provider_unavailable_reason(provider_of(key), settings)
            if reason:
                overrides.pop("model_id")
                return overrides, [f"{reason}; the model selection was not applied"]
            overrides["model_id"] = key
        return overrides, []

    provider_id = overrides["provider"]
    reason = provider_unavailable_reason(provider_id, settings)
    if reason is None and "model_id" in overrides:
        reason = _pair_error(provider_id, model_id)
    if reason:
        overrides.pop("provider")
        overrides.pop("model_id", None)
        return overrides, [f"{reason}; the provider and model selection was not applied"]

    if "model_id" in overrides:
        overrides["model_id"] = _key(model_id, provider_id)
    elif provider_id != current_provider:
        overrides["model_id"] = provider_default_model(provider_id, settings)
    return overrides, []


def scoped_model(configured: str | None, turn_model_id: str) -> str:
    """``configured`` when it is a model of the turn's provider, else the turn's own model."""
    if configured and provider_of(configured) == provider_of(turn_model_id):
        return configured
    return turn_model_id


def is_local_inference(model_id: Any) -> bool:
    """Whether ``model_id``'s provider is marked ``local_inference`` (its turns ignore setting overrides)."""
    config = _configs().get(provider_of(model_id))
    return bool(config and config.local_inference)


def fallback_model_for(chat_config: Any) -> str | None:
    """Fallback model of the turn's provider, or ``None``; never a model of another provider.

    The default provider uses ``fallback_model`` of the settings (derived from
    its entry); other providers their own entry's ``fallback_model``.
    """
    provider_id = provider_of(chat_config.model_id)
    if provider_id == _registry.default_provider_id():
        candidate = getattr(chat_config, "fallback_model", None)
    else:
        config = _configs().get(provider_id)
        candidate = _key(config.fallback_model, provider_id) if config and config.fallback_model else None
    return candidate if candidate and provider_of(candidate) == provider_id else None
