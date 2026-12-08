"""Provider-neutral model references and the adapter protocol.

Every chat model, embeddings client and capability lookup goes through a
:class:`ModelProvider` resolved from the
:class:`~autolangchat.providers.registry.ProviderRegistry`, so adding an LLM
backend means writing one adapter instead of touching every call site. See
``docs/wiki/architecture.md`` ("Provider layer") for how to add one.

This module must stay free of ``autolangchat.config`` imports: ``config.py``
uses :class:`ModelRef` to normalize model ids during validation.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from pydantic import SecretStr

from ..exceptions import ConfigurationError

# Provider ids are persisted next to model ids, so they are restricted to
# slugs. A dot is never allowed, which keeps ``provider_id:model_id`` apart
# from Bedrock ids that contain a colon themselves (``amazon.nova-pro-v1:0``).
PROVIDER_ID_PATTERN = re.compile(r"[a-z0-9][a-z0-9_-]*")

# Substrings (lower-cased) of errors raised when a request overflows the
# model's context window.
CONTEXT_OVERFLOW_PHRASES = (
    "too many tokens",
    "input is too long",
    "context length exceeded",
    "maximum context",
)


@dataclass(frozen=True)
class ModelRef:
    """A model on a specific provider; string form ``provider_id:model_id``."""

    provider_id: str
    model_id: str

    def __str__(self) -> str:
        return f"{self.provider_id}:{self.model_id}"

    @classmethod
    def parse(
        cls,
        value: str | ModelRef,
        *,
        default_provider_id: str,
        provider_ids: Collection[str],
    ) -> "ModelRef":
        """Parse ``provider_id:model_id`` or a bare model id.

        The text before the first ``:`` is a provider id only when it names
        one of ``provider_ids``; anything else (including Bedrock ids such as
        ``meta.llama3-3-70b-instruct-v1:0``) is a bare id on
        ``default_provider_id``.
        """
        if isinstance(value, ModelRef):
            return value
        text = value.strip() if isinstance(value, str) else ""
        if not text:
            raise ValueError("A model reference must be a non-empty string")
        prefix, separator, model_id = text.partition(":")
        if separator and prefix in provider_ids:
            model_id = model_id.strip()
            if not model_id:
                raise ValueError(f"Model reference '{text}' has no model id after the provider prefix")
            return cls(prefix, model_id)
        return cls(default_provider_id, text)

    def key(self, default_provider_id: str) -> str:
        """Canonical string: the bare model id on the default provider, else ``provider_id:model_id``."""
        return self.model_id if self.provider_id == default_provider_id else str(self)


@dataclass(frozen=True)
class ModelCapabilities:
    """What a model accepts. ``None`` token limits mean unknown."""

    tool_calling: bool = True
    temperature: bool = True
    max_input_tokens: int | None = None
    max_output_tokens: int | None = None
    prompt_caching: bool = False


@dataclass(frozen=True)
class ModelProfile:
    """One catalog entry returned by :meth:`ModelProvider.list_models`.

    Minimal until XMGPLAT-12420 defines the full provider-neutral profile.
    """

    ref: ModelRef
    name: str
    capabilities: ModelCapabilities


@dataclass(frozen=True)
class ChatModelParams:
    """Per-call generation parameters. ``None`` omits the parameter from the request."""

    max_tokens: int | None = None
    temperature: float | None = None
    top_p: float | None = None
    read_timeout: int | None = None

    @classmethod
    def from_config(cls, chat_config: Any, **overrides: Any) -> "ChatModelParams":
        """Sampling parameters from ``chat_config``, with explicit ``overrides`` on top."""
        values = {name: getattr(chat_config, name, None) for name in ("max_tokens", "temperature", "top_p")}
        values.update(overrides)
        return cls(**values)


@dataclass(frozen=True)
class ProviderConfig:
    """Declaration of one provider, loaded from the provider list (see :mod:`autolangchat.providers.loader`).

    Only the fields relevant to ``type`` are set; the loader enforces which
    ones are required. ``credential`` is the secret ``credential_ref`` resolved
    at load time (``None`` for ``ambient``).
    """

    id: str
    type: str
    label: str = ""
    credential_ref: str = "ambient"
    default: bool = False
    default_model: str = ""
    fallback_model: str | None = None
    available_models: tuple[str, ...] = ()
    # Bedrock
    region: str | None = None
    default_region: str | None = None
    discovery: bool = True
    # OpenAI / OpenAI-compatible
    base_url: str | None = None
    organization: str | None = None
    ca_bundle: str | None = None
    verify_ssl: bool = True
    timeout: float | None = None
    max_retries: int | None = None
    # Not for secrets: use ``credential_ref``.
    headers: Mapping[str, str] = field(default_factory=dict, repr=False)
    credential: SecretStr | None = field(default=None, repr=False, compare=False)


@runtime_checkable
class ModelProvider(Protocol):
    """Adapter for one LLM backend.

    Callers never construct SDK clients themselves: they resolve a provider
    from the registry and use these methods. Model refs passed in always
    carry this provider's id.
    """

    id: str
    label: str
    type: str
    supports_embeddings: bool

    def build_chat_model(self, ref: ModelRef, params: ChatModelParams, tools: list[Any] | None = None) -> Any:
        """A LangChain chat model (``ainvoke``/``astream``), bound to ``tools`` when the model supports them."""

    def build_embeddings(self, ref: ModelRef) -> Any:
        """An embeddings client exposing ``generate_embedding``/``generate_embeddings_batch`` for ``ref``."""

    def list_models(self) -> list[ModelProfile]:
        """The static model catalog of this provider."""

    async def discover_models(self) -> set[str] | None:
        """Model ids invocable with the current credentials, or ``None`` when that can't be determined."""

    def capabilities(self, ref: ModelRef) -> ModelCapabilities:
        """Capabilities of ``ref``; conservative defaults for unknown models."""

    async def health(self, ref: ModelRef) -> None:
        """Make a minimal request to ``ref``; raise when the provider can't serve it."""

    def is_context_overflow(self, exc: BaseException) -> bool:
        """Whether ``exc`` means the request exceeded the model's context window."""

    def retry_ref_for_error(self, ref: ModelRef, exc: BaseException) -> ModelRef | None:
        """A model to retry once with after ``exc``, or ``None`` when the error isn't retryable that way."""

    def normalize_usage(self, usage_metadata: Any) -> dict[str, int]:
        """Token usage as ``input_tokens``/``output_tokens`` plus optional ``cache_read_tokens``/``cache_write_tokens``."""


class BaseModelProvider:
    """Defaults shared by adapters; subclasses implement the model-specific methods."""

    id: str
    label: str
    type: str
    supports_embeddings = False

    def __init__(self, config: ProviderConfig):
        self.id = config.id
        self.label = config.label or config.id

    def build_embeddings(self, ref: ModelRef) -> Any:
        raise ConfigurationError(f"Provider '{self.id}' (type '{self.type}') does not support embeddings")

    async def discover_models(self) -> set[str] | None:
        return None

    def is_context_overflow(self, exc: BaseException) -> bool:
        message = str(exc).lower()
        return any(phrase in message for phrase in CONTEXT_OVERFLOW_PHRASES)

    def retry_ref_for_error(self, ref: ModelRef, exc: BaseException) -> ModelRef | None:
        return None

    def normalize_usage(self, usage_metadata: Any) -> dict[str, int]:
        return normalize_usage(usage_metadata)


def normalize_usage(usage_metadata: Any) -> dict[str, int]:
    """Usage from LangChain's ``AIMessage.usage_metadata``; ``{}`` when absent."""
    # Deferred: usage.ledger imports config, which imports this module.
    from ..usage.ledger import cache_token_counts

    if not usage_metadata:
        return {}
    usage = {
        "input_tokens": usage_metadata.get("input_tokens"),
        "output_tokens": usage_metadata.get("output_tokens"),
    }
    counts = cache_token_counts(usage_metadata)
    usage.update({key: counts[key] for key in ("cache_read_tokens", "cache_write_tokens") if key in counts})
    return usage


def bind_tools(llm: Any, model_id: str, tools: Iterable[Any] | None, supported: bool, logger: Any) -> Any:
    """Bind ``tools`` to ``llm`` when the model supports tool calling; never fails the build."""
    tools = list(tools or [])
    if not tools:
        return llm
    if not supported:
        logger.warning(
            "Model '%s' does not support tool calling; skipping bind_tools for %d tool(s)", model_id, len(tools)
        )
        return llm
    try:
        bound = llm.bind_tools(tools)
        logger.debug("LLM bound with %d tool(s)", len(tools))
        return bound
    except Exception as exc:
        logger.warning("Could not bind tools to LLM: %s", exc)
        return llm
