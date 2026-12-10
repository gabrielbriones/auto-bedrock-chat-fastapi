"""Load and validate the administrator-declared provider list.

The list comes from ``AUTOCHAT_PROVIDERS_FILE`` (a YAML or JSON file) or
``AUTOCHAT_PROVIDERS`` (inline JSON); setting both is an error. Each entry is
validated against the schema of its ``type`` and turned into a
:class:`~autolangchat.providers.base.ProviderConfig`. Secrets are never part of
the list: ``credential_ref`` names where to get them (``ambient`` or
``env:<VAR>``) and is resolved here, once.

Error messages name the entry and field but never echo configured values, which
may be pasted secrets.

This module must stay free of top-level ``autolangchat.config`` imports.
"""

from __future__ import annotations

import json
import logging
import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from ..exceptions import ConfigurationError
from .base import PROVIDER_ID_PATTERN, ModelRef, ProviderConfig
from .credentials import resolve_credential

logger = logging.getLogger(__name__)

FILE_SETTING = "AUTOCHAT_PROVIDERS_FILE"
INLINE_SETTING = "AUTOCHAT_PROVIDERS"
DOCS_HINT = "See docs/wiki/configuration.md (LLM providers)."


class _Entry(BaseModel):
    """Fields shared by every provider type."""

    model_config = ConfigDict(extra="forbid")

    id: str
    label: str = ""
    default: bool = False
    credential_ref: str = "ambient"
    default_model: str = Field(min_length=1)
    fallback_model: str | None = None
    available_models: list[str] = Field(default_factory=list)

    @field_validator("id")
    @classmethod
    def _valid_id(cls, value: str) -> str:
        if not PROVIDER_ID_PATTERN.fullmatch(value):
            raise ValueError("must match [a-z0-9][a-z0-9_-]*")
        return value

    @field_validator("default_model", "fallback_model")
    @classmethod
    def _stripped(cls, value: str | None) -> str | None:
        if value is None:
            return value
        value = value.strip()
        if not value:
            raise ValueError("must not be blank")
        return value


class _HttpEntry(_Entry):
    """Fields shared by the OpenAI-style types."""

    base_url: str | None = None
    timeout: float | None = Field(default=None, gt=0)
    max_retries: int | None = Field(default=None, ge=0)

    @field_validator("base_url")
    @classmethod
    def _http_url(cls, value: str | None) -> str | None:
        if value is not None and not re.match(r"https?://\S+$", value):
            raise ValueError("must be an http(s) URL")
        return value


class _BedrockEntry(_Entry):
    type: Literal["bedrock"]
    region: str = Field(min_length=1)
    default_region: str | None = None
    discovery: bool = True

    @field_validator("default_region")
    @classmethod
    def _profile_prefix(cls, value: str | None) -> str | None:
        if value is None:
            return value
        from ..config import MODEL_ID_REGION_PREFIXES  # deferred: config imports this package

        prefix = value.strip().lower()
        if prefix not in MODEL_ID_REGION_PREFIXES:
            raise ValueError(f"must be one of {sorted(MODEL_ID_REGION_PREFIXES)}")
        return prefix


class _OpenAIEntry(_HttpEntry):
    type: Literal["openai"]
    organization: str | None = None


class _OpenAICompatibleEntry(_HttpEntry):
    type: Literal["openai_compatible"]
    base_url: str
    headers: dict[str, str] = Field(default_factory=dict)
    ca_bundle: str | None = None
    verify_ssl: bool = True


_ENTRY_TYPES: dict[str, type[_Entry]] = {
    "bedrock": _BedrockEntry,
    "openai": _OpenAIEntry,
    "openai_compatible": _OpenAICompatibleEntry,
}


def _describe(entry_id: str, error: ValidationError) -> str:
    """Problems of one entry as ``field: message`` pairs, without the offending values."""
    problems = "; ".join(
        f"{'.'.join(str(part) for part in item['loc']) or 'entry'}: {item['msg']}" for item in error.errors()
    )
    return f"Invalid LLM provider {entry_id!r}: {problems}. {DOCS_HINT}"


def _parse_entry(raw: Any, position: int) -> ProviderConfig:
    label = f"#{position + 1}"
    if not isinstance(raw, Mapping):
        raise ConfigurationError(f"LLM provider {label} must be an object. {DOCS_HINT}")
    entry_id = raw.get("id")
    if isinstance(entry_id, str) and entry_id:
        label = entry_id
    entry_type = raw.get("type")
    schema = _ENTRY_TYPES.get(entry_type) if isinstance(entry_type, str) else None
    if schema is None:
        raise ConfigurationError(
            f"LLM provider {label!r} has an unknown or missing type (supported: {sorted(_ENTRY_TYPES)}). {DOCS_HINT}"
        )
    try:
        entry = schema.model_validate(dict(raw))
    except ValidationError as exc:
        raise ConfigurationError(_describe(label, exc)) from None

    try:
        credential = resolve_credential(entry.credential_ref)
    except ConfigurationError as exc:
        raise ConfigurationError(f"LLM provider {entry.id!r}: {exc}") from None

    values = entry.model_dump(exclude={"available_models"})
    return ProviderConfig(
        **values,
        available_models=tuple(entry.available_models),
        credential=credential,
    )


def parse_provider_configs(data: Any) -> list[ProviderConfig]:
    """Validate parsed provider-list data (a list, or ``{"providers": [...]}``) into provider configs."""
    if isinstance(data, Mapping) and set(data) == {"providers"}:
        data = data["providers"]
    if not isinstance(data, list) or not data:
        raise ConfigurationError(f"The LLM provider list must be a non-empty list of providers. {DOCS_HINT}")

    configs = [_parse_entry(raw, position) for position, raw in enumerate(data)]

    seen: set[str] = set()
    for config in configs:
        if config.id in seen:
            raise ConfigurationError(f"Duplicate LLM provider id {config.id!r}. {DOCS_HINT}")
        seen.add(config.id)
    defaults = [config.id for config in configs if config.default]
    if len(defaults) > 1:
        raise ConfigurationError(f"Only one LLM provider may set default: true; got {defaults}. {DOCS_HINT}")
    _validate_model_catalogs(configs)
    return configs


def _catalog_adapters(configs: list[ProviderConfig]) -> dict[str, Any]:
    """Adapters used only to read model catalogs, by provider id; types without an adapter have no catalog."""
    from .registry import _PROVIDER_TYPES  # deferred: the registry imports this module

    adapters: dict[str, Any] = {}
    for config in configs:
        factory = _PROVIDER_TYPES.get(config.type)
        if factory is None:
            continue
        try:
            adapters[config.id] = factory(config, None)
        except ConfigurationError:
            continue  # reported, with the entry's settings, when the registry is built
    return adapters


def _validate_model_catalogs(configs: list[ProviderConfig]) -> None:
    """Every entry's model fields must be in the catalog of their own provider, not just the default's.

    A model may be written ``provider_id:model_id``; it is checked against the
    catalog of the provider it names. A ``fallback_model`` must belong to the
    entry's own provider. Models of a provider type with no adapter yet are
    accepted (that provider fails clearly when it is used).
    """
    adapters = _catalog_adapters(configs)
    ids = {config.id for config in configs}

    def problem(config: ProviderConfig, value: str) -> str | None:
        try:
            ref = ModelRef.parse(value, default_provider_id=config.id, provider_ids=ids)
        except ValueError:
            return "is not a valid model reference"
        adapter = adapters.get(ref.provider_id)
        if adapter is None or adapter.accepts_model(ref):
            return None
        return f"is not a recognized {adapter.catalog_label}"

    for config in configs:
        for field_name, value in (("default_model", config.default_model), ("fallback_model", config.fallback_model)):
            reason = problem(config, value) if value else None
            if reason:
                raise ConfigurationError(f"LLM provider {config.id!r}: {field_name} '{value}' {reason}. {DOCS_HINT}")
        if config.fallback_model:
            owner = ModelRef.parse(config.fallback_model, default_provider_id=config.id, provider_ids=ids).provider_id
            if owner != config.id:
                raise ConfigurationError(
                    f"LLM provider {config.id!r}: fallback_model '{config.fallback_model}' belongs to provider "
                    f"{owner!r}; the fallback must be a model of the same provider. {DOCS_HINT}"
                )
        bad = [value for value in config.available_models if problem(config, value)]
        if bad:
            raise ConfigurationError(
                f"LLM provider {config.id!r}: available_models contains unrecognized model id(s): {bad}. {DOCS_HINT}"
            )


def _setting(name: str, environ: Mapping[str, str] | None) -> str | None:
    """``name`` from ``environ`` (the process environment and the .env file when ``None``); blank counts as unset.

    The ``.env`` file is the one :class:`~autolangchat.config.ChatConfig` reads by default (``.env``, or
    ``.env.test`` under pytest) in the working directory. A custom ``ChatConfig(_env_file=...)`` does not carry
    provider settings: put them in the process environment or in that default file.
    """
    value = os.environ.get(name) if environ is None else environ.get(name)
    if value is None and environ is None:
        from dotenv import dotenv_values

        from ..config import _get_env_file  # deferred: config imports this package

        value = dotenv_values(_get_env_file()).get(name)
    return value if value and value.strip() else None


def _read_file(path: Path) -> Any:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigurationError(f"Cannot read {FILE_SETTING} {str(path)!r}: {exc.strerror or 'I/O error'}") from None
    try:
        if path.suffix.lower() == ".json":
            return json.loads(text)
        return yaml.safe_load(text)
    except json.JSONDecodeError as exc:
        raise ConfigurationError(
            f"{FILE_SETTING} {str(path)!r} is not valid JSON: {exc.msg} (line {exc.lineno})"
        ) from None
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f" (line {mark.line + 1})" if mark else ""
        problem = getattr(exc, "problem", None) or "invalid syntax"
        raise ConfigurationError(f"{FILE_SETTING} {str(path)!r} is not valid YAML: {problem}{where}") from None


def _read_inline(text: str) -> Any:
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        # Until XMGPLAT-12422, AUTOCHAT_PROVIDERS held the model-family allowlist.
        raise ConfigurationError(
            f"{INLINE_SETTING} is not valid JSON: {exc.msg} (line {exc.lineno}). It now holds the LLM provider list; "
            "the model-family allowlist it used to hold is AUTOCHAT_MODEL_FAMILY."
        ) from None


def load_provider_configs(environ: Mapping[str, str] | None = None) -> list[ProviderConfig] | None:
    """The configured provider list, or ``None`` when neither setting is present.

    ``environ`` overrides the process environment and ``.env`` file (tests).
    Raises :class:`ConfigurationError` for any invalid configuration.
    """
    file_value = _setting(FILE_SETTING, environ)
    inline_value = _setting(INLINE_SETTING, environ)
    if file_value and inline_value:
        raise ConfigurationError(f"Set only one of {FILE_SETTING} and {INLINE_SETTING}, not both. {DOCS_HINT}")
    if file_value:
        return parse_provider_configs(_read_file(Path(file_value.strip())))
    if inline_value:
        return parse_provider_configs(_read_inline(inline_value))
    return None


def _mtime(path: str | None) -> int | None:
    if not path:
        return None
    try:
        return Path(path.strip()).stat().st_mtime_ns
    except OSError:
        return None


def _settings_fingerprint() -> tuple:
    """Cheap identity of where the provider settings can come from: the two process variables and the .env file.

    A few dictionary reads and one ``stat`` -- no file is parsed -- so it can
    run on every :func:`get_configured_providers` call.
    """
    from ..config import _get_env_file  # deferred: config imports this package

    env_path = _get_env_file()
    try:
        stat = os.stat(env_path)
        stamp: tuple | None = (stat.st_mtime_ns, stat.st_size)
    except OSError:
        stamp = None
    return (os.environ.get(FILE_SETTING), os.environ.get(INLINE_SETTING), os.path.abspath(env_path), stamp)


# (settings fingerprint, provider file path, provider file mtime, loaded list)
_cache: tuple[tuple, str | None, int | None, list[ProviderConfig] | None] | None = None


def get_configured_providers() -> list[ProviderConfig] | None:
    """:func:`load_provider_configs` for the process settings, loaded once.

    Reloaded only when the settings (process environment or ``.env`` file) or
    the provider file change, which is detected without parsing anything;
    ``env:`` credentials are therefore read at startup, not per request.
    """
    global _cache
    fingerprint = _settings_fingerprint()
    if _cache is not None and _cache[0] == fingerprint and _mtime(_cache[1]) == _cache[2]:
        return _cache[3]
    configs = load_provider_configs()
    file_path = _setting(FILE_SETTING, None)
    _cache = (fingerprint, file_path, _mtime(file_path), configs)
    if configs:
        logger.info("Loaded %d LLM provider(s): %s", len(configs), ", ".join(config.id for config in configs))
    return configs


def clear_provider_config_cache() -> None:
    """Forget the loaded provider list (tests)."""
    global _cache
    _cache = None


def require_configured_providers() -> list[ProviderConfig]:
    """The configured provider list; startup fails when none is configured (there is no implicit provider)."""
    configs = get_configured_providers()
    if not configs:
        raise ConfigurationError(
            f"No LLM provider is configured. Set {FILE_SETTING} (a YAML/JSON file) or {INLINE_SETTING} "
            f"(inline JSON) with at least one provider. {DOCS_HINT}"
        )
    return configs


def validate_provider_credentials(configs: list[ProviderConfig]) -> None:
    """Minimal startup check for ``credential_ref: ambient`` Bedrock providers: boto3 finds credentials.

    Full per-type validation belongs to the adapters. Static ``env:`` secrets are
    already resolved (and checked) when the list is loaded.
    """
    if not any(config.type == "bedrock" and config.credential_ref.strip() == "ambient" for config in configs):
        return
    import boto3

    try:
        credentials = boto3.Session().get_credentials()
    except Exception as exc:
        raise ConfigurationError(f"AWS configuration error: {exc}") from None
    if not credentials:
        raise ConfigurationError(
            "AWS credentials not found for a Bedrock provider with credential_ref 'ambient'. Configure the AWS CLI, "
            "set the AWS_* environment variables, or use an IAM role."
        )
