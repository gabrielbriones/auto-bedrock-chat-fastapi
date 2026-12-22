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
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from pydantic import SecretStr

from ..defaults import DEFAULT_MAX_INPUT_TOKENS_UNKNOWN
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

# Extra phrases (lower-cased) of the same error from OpenAI-style backends: OpenAI and Azure
# (``context_length_exceeded``), vLLM, LiteLLM, Ollama and gateways in front of other vendors.
OPENAI_CONTEXT_OVERFLOW_PHRASES = (
    "context_length_exceeded",
    "reduce the length of the messages",
    "reduce the length of the prompt",
    "reduce the length of the input",
    "maximum input length",
    "context window exceeded",
    "exceeds the context window",
    "exceeded the context window",
    "contextwindowexceeded",
    "prompt is too long",
    "exceeded max context length",
    "longer than the model's context length",
)

# Conservative characters per token used to clip embedding inputs to a model's ``max_input_tokens``.
EMBEDDING_CHARS_PER_TOKEN = 3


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


def _is_positive_number(value: Any, kind: type | tuple[type, ...]) -> bool:
    return isinstance(value, kind) and not isinstance(value, bool) and value > 0


@dataclass(frozen=True)
class ModelPricing:
    """Price of a model per million tokens.

    ``cache_read_per_million`` / ``cache_write_per_million`` are optional; the usage pricing table prices cached
    tokens at the input rate when they are not set.
    """

    input_per_million: float
    output_per_million: float
    currency: str = "USD"
    cache_read_per_million: float | None = None
    cache_write_per_million: float | None = None

    def __post_init__(self) -> None:
        for name in ("input_per_million", "output_per_million"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
                raise ValueError(f"{name} must be a non-negative number, got {value!r}")
        for name in ("cache_read_per_million", "cache_write_per_million"):
            value = getattr(self, name)
            if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0):
                raise ValueError(f"{name} must be a non-negative number, got {value!r}")


@dataclass(frozen=True)
class ModelProfile:
    """Provider-neutral description of one model: what it accepts and the limits derived from it.

    Returned by :meth:`ModelProvider.list_models` / :meth:`ModelProvider.get_profile`. A model its
    provider has no profile for gets :meth:`ModelProvider.default_profile` (``is_default=True``): the
    field defaults below plus ``max_input_tokens=DEFAULT_MAX_INPUT_TOKENS_UNKNOWN``, documented in
    ``docs/wiki/configuration.md`` ("Model profiles").

    ``family`` is the raw model-family key (``"anthropic"``) used for chars-per-token ratios;
    ``chars_per_token`` overrides those ratios for every content kind. ``None`` token limits mean
    unknown: the output cap is then not clamped.
    """

    ref: ModelRef
    name: str = ""
    family: str = ""
    max_input_tokens: int | None = None
    max_output_tokens: int | None = None
    supports_temperature: bool = True
    supports_top_p: bool = True
    tool_calling: bool = True
    reasoning: bool = False
    prompt_caching: bool = False
    chars_per_token: float | None = None
    pricing: ModelPricing | None = None
    is_default: bool = False

    def __post_init__(self) -> None:
        if not self.name:
            object.__setattr__(self, "name", self.ref.model_id)
        object.__setattr__(self, "family", (self.family or "").lower())
        for name in ("max_input_tokens", "max_output_tokens"):
            value = getattr(self, name)
            if value is not None and not _is_positive_number(value, int):
                raise ValueError(f"{name} must be a positive integer, got {value!r}")
        if self.chars_per_token is not None and not _is_positive_number(self.chars_per_token, (int, float)):
            raise ValueError(f"chars_per_token must be a positive number, got {self.chars_per_token!r}")

    @property
    def capabilities(self) -> ModelCapabilities:
        return ModelCapabilities(
            tool_calling=self.tool_calling,
            temperature=self.supports_temperature,
            max_input_tokens=self.max_input_tokens,
            max_output_tokens=self.max_output_tokens,
            prompt_caching=self.prompt_caching,
        )


@dataclass(frozen=True)
class EmbeddingModelProfile:
    """Provider-neutral description of one embedding model: the settings its knowledge-base embedding set uses.

    Vectors are only comparable with vectors of the same model, so every embedding set is built from one profile.
    ``dimensions`` is the width of every vector; ``request_dimensions`` sends it with each request, for models whose
    output width is configurable (Titan Text Embeddings v2, OpenAI ``text-embedding-3-*``). ``batch_size`` caps the
    texts sent per request and ``max_input_tokens`` the length of each text (longer texts are clipped).
    ``query_prefix`` / ``document_prefix`` are prepended for models trained with them (E5, BGE, nomic-embed).
    ``max_batches_per_minute`` throttles embedding-set builds (``None``: no limit); queries are never throttled.
    """

    ref: ModelRef
    dimensions: int
    name: str = ""
    batch_size: int = 16
    max_input_tokens: int | None = None
    query_prefix: str = ""
    document_prefix: str = ""
    request_dimensions: bool = False
    max_batches_per_minute: int | None = None

    def __post_init__(self) -> None:
        if not self.name:
            object.__setattr__(self, "name", self.ref.model_id)
        for name in ("dimensions", "batch_size"):
            if not _is_positive_number(getattr(self, name), int):
                raise ValueError(f"{name} must be a positive integer, got {getattr(self, name)!r}")
        for name in ("max_input_tokens", "max_batches_per_minute"):
            value = getattr(self, name)
            if value is not None and not _is_positive_number(value, int):
                raise ValueError(f"{name} must be a positive integer, got {value!r}")

    def prepare_query(self, text: str) -> str:
        """``text`` as the model expects a search query."""
        return self._clip(self.query_prefix + text)

    def prepare_document(self, text: str) -> str:
        """``text`` as the model expects a document (a knowledge-base chunk)."""
        return self._clip(self.document_prefix + text)

    def batches(self, texts: Sequence[str]) -> Iterator[list[str]]:
        """``texts`` in request-sized batches, in order."""
        for start in range(0, len(texts), self.batch_size):
            yield list(texts[start : start + self.batch_size])

    def _clip(self, text: str) -> str:
        if self.max_input_tokens is None:
            return text
        return text[: self.max_input_tokens * EMBEDDING_CHARS_PER_TOKEN]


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
class AwsCredentials:
    """Static AWS credentials of a Bedrock provider, resolved at load time (never shown in ``repr``)."""

    access_key_id: SecretStr = field(repr=False)
    secret_access_key: SecretStr = field(repr=False)
    session_token: SecretStr | None = field(default=None, repr=False)

    def boto3_kwargs(self) -> dict[str, str]:
        """Arguments for ``boto3.Session`` / ``boto3.client``."""
        kwargs = {
            "aws_access_key_id": self.access_key_id.get_secret_value(),
            "aws_secret_access_key": self.secret_access_key.get_secret_value(),
        }
        if self.session_token is not None:
            kwargs["aws_session_token"] = self.session_token.get_secret_value()
        return kwargs

    def langchain_kwargs(self) -> dict[str, SecretStr]:
        """Arguments for ``ChatBedrockConverse``, which takes secrets as ``SecretStr``."""
        kwargs = {"aws_access_key_id": self.access_key_id, "aws_secret_access_key": self.secret_access_key}
        if self.session_token is not None:
            kwargs["aws_session_token"] = self.session_token
        return kwargs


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
    local_inference: bool = False
    # Bedrock
    region: str | None = None
    default_region: str | None = None
    discovery: bool = True
    # OpenAI / OpenAI-compatible
    base_url: str | None = None
    organization: str | None = None
    verify_ssl: bool = True
    timeout: float | None = None
    max_retries: int | None = None
    # Credential-free URL; kept out of ``repr`` like the other connection details.
    proxy: str | None = field(default=None, repr=False)
    # Bedrock: static keys from the entry's ``aws_*`` references, else the ``.env`` file's ``AWS_*``; ``None`` when the
    # AWS credential chain applies.
    aws_credentials: AwsCredentials | None = field(default=None, repr=False, compare=False)
    # Declared model catalog (``models:`` of the entry): the whole catalog of ``openai_compatible``, additions to and
    # overrides of the packaged one for ``openai``.
    models: tuple[ModelProfile, ...] = ()
    # Profile fields each declared model's entry set (by model id); a declared model that is also in the provider's
    # packaged catalog overrides only those fields.
    model_fields: Mapping[str, frozenset[str]] = field(default_factory=dict, repr=False, compare=False)
    # Declared embedding models (``embedding_models:`` of the entry), already merged with the packaged profile of the
    # same id; they add to and override the provider's packaged embedding catalog.
    embedding_models: tuple[EmbeddingModelProfile, ...] = ()
    # Plain extra headers; a header whose value is ``env:<VAR>`` goes to ``secret_headers`` once resolved.
    headers: Mapping[str, str] = field(default_factory=dict, repr=False)
    secret_headers: Mapping[str, SecretStr] = field(default_factory=dict, repr=False, compare=False)
    credential: SecretStr | None = field(default=None, repr=False, compare=False)


@dataclass(frozen=True)
class ResponseInfo:
    """What a provider's response says about itself, normalized.

    ``stop_reason`` uses Bedrock Converse's vocabulary, which the graph keys on: ``end_turn`` and ``tool_use`` are
    normal ends, ``max_tokens`` is a truncated answer. ``model_id`` is ``None`` when the response doesn't name a
    model this provider recognizes; callers then use the id they requested.
    """

    model_id: str | None = None
    stop_reason: str | None = None

    @classmethod
    def from_converse(cls, response_metadata: Mapping[str, Any]) -> "ResponseInfo":
        """Bedrock Converse's keys: ``modelId`` (or ``model_id``) and ``stopReason``."""
        return cls(
            model_id=response_metadata.get("modelId") or response_metadata.get("model_id"),
            stop_reason=response_metadata.get("stopReason"),
        )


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
        """An :class:`~autolangchat.embeddings.EmbeddingClient` for ``ref``, configured by its embedding profile."""

    def list_embedding_models(self) -> list[EmbeddingModelProfile]:
        """The embedding models this provider has a profile for: packaged ones plus the entry's declared ones."""

    def embedding_profile(self, ref: ModelRef) -> EmbeddingModelProfile | None:
        """The embedding profile of ``ref``, or ``None`` when this provider has none."""

    def list_models(self) -> list[ModelProfile]:
        """The static model catalog of this provider."""

    def get_profile(self, ref: ModelRef) -> ModelProfile | None:
        """The catalog profile of ``ref``, or ``None`` when this provider has none."""

    def default_profile(self, ref: ModelRef) -> ModelProfile:
        """Conservative profile (``is_default=True``) for a model :meth:`get_profile` doesn't know."""

    def accepts_model(self, ref: ModelRef) -> bool:
        """Whether ``ref`` may be configured or selected (checked by the config validators)."""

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

    def response_info(self, ref: ModelRef, response_metadata: Mapping[str, Any]) -> "ResponseInfo":
        """The model id and stop reason a response reports, as autolangchat's graph expects them."""

    def redact_error(self, exc: BaseException) -> str:
        """``exc`` as text that is safe to show or log (no credentials)."""


def require_embedding_profile(provider: ModelProvider, ref: ModelRef) -> EmbeddingModelProfile:
    """The embedding profile of ``ref`` on ``provider``; a :class:`ConfigurationError` when it can't embed with it."""
    if not provider.supports_embeddings:
        raise ConfigurationError(
            f"Embedding model '{ref.model_id}' resolves to provider '{provider.id}' (type '{provider.type}'), "
            "which has no embeddings support. Use '<provider id>:<model id>' of a provider that has "
            "(a bare id belongs to the default provider)."
        )
    profile = provider.embedding_profile(ref)
    if profile is None:
        raise ConfigurationError(
            f"Embedding model '{ref.model_id}' has no embedding profile on provider '{provider.id}': declare it under "
            "that provider's embedding_models with its dimensions (a bare id belongs to the default provider). "
            "See docs/wiki/configuration.md (LLM providers)."
        )
    return profile


class BaseModelProvider:
    """Defaults shared by adapters; subclasses implement the model-specific methods."""

    id: str
    label: str
    type: str
    supports_embeddings = False

    def __init__(self, config: ProviderConfig):
        self.id = config.id
        self.label = config.label or config.id
        self._declared_embedding_models = config.embedding_models

    @property
    def catalog_label(self) -> str:
        """How validation errors name this provider's catalog ("... is not a recognized <catalog_label>")."""
        return f"model of provider '{self.id}'"

    def list_models(self) -> list[ModelProfile]:
        return []

    def get_profile(self, ref: ModelRef) -> ModelProfile | None:
        return next((profile for profile in self.list_models() if profile.ref.model_id == ref.model_id), None)

    def default_profile(self, ref: ModelRef) -> ModelProfile:
        # Adapters that only implement capabilities() still get their known limits.
        caps = self.capabilities(ref)
        return ModelProfile(
            ref=ref,
            max_input_tokens=caps.max_input_tokens or DEFAULT_MAX_INPUT_TOKENS_UNKNOWN,
            max_output_tokens=caps.max_output_tokens,
            supports_temperature=caps.temperature,
            supports_top_p=caps.temperature,
            tool_calling=caps.tool_calling,
            prompt_caching=caps.prompt_caching,
            is_default=True,
        )

    def accepts_model(self, ref: ModelRef) -> bool:
        """Models of the catalog; any model while the provider declares none."""
        models = self.list_models()
        return not models or any(profile.ref.model_id == ref.model_id for profile in models)

    def capabilities(self, ref: ModelRef) -> ModelCapabilities:
        profile = self.get_profile(ref)
        return profile.capabilities if profile else ModelCapabilities()

    def build_embeddings(self, ref: ModelRef) -> Any:
        raise ConfigurationError(f"Provider '{self.id}' (type '{self.type}') does not support embeddings")

    def list_embedding_models(self) -> list[EmbeddingModelProfile]:
        if not self.supports_embeddings:
            return []
        from .embedding_profiles import packaged_embedding_profiles  # deferred: it imports this module

        catalog = {profile.ref.model_id: profile for profile in packaged_embedding_profiles(self.type, self.id)}
        catalog.update((profile.ref.model_id, profile) for profile in self._declared_embedding_models)
        return sorted(catalog.values(), key=lambda profile: profile.ref.model_id)

    def embedding_profile(self, ref: ModelRef) -> EmbeddingModelProfile | None:
        return next((profile for profile in self.list_embedding_models() if profile.ref.model_id == ref.model_id), None)

    async def discover_models(self) -> set[str] | None:
        return None

    def is_context_overflow(self, exc: BaseException) -> bool:
        message = str(exc).lower()
        return any(phrase in message for phrase in CONTEXT_OVERFLOW_PHRASES)

    def retry_ref_for_error(self, ref: ModelRef, exc: BaseException) -> ModelRef | None:
        return None

    def normalize_usage(self, usage_metadata: Any) -> dict[str, int]:
        return normalize_usage(usage_metadata)

    def redact_error(self, exc: BaseException) -> str:
        """``exc`` as text that is safe to show or log; adapters holding secrets override this."""
        return str(exc)

    def response_info(self, ref: ModelRef, response_metadata: Mapping[str, Any]) -> ResponseInfo:
        """Bedrock Converse's keys (``modelId``, ``stopReason``); adapters of other vocabularies override this."""
        return ResponseInfo.from_converse(response_metadata)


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
