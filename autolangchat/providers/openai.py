"""Adapter for OpenAI and OpenAI-compatible backends (internal gateways, vLLM, LiteLLM, ...).

One class serves both provider types; they differ only in configuration: ``openai_compatible`` requires a
``base_url``, ``openai`` defaults it to the OpenAI API. Chat models are LangChain ``ChatOpenAI`` instances, from
the optional ``langchain-openai`` package (``pip install autolangchat[openai]``).

The model catalog depends on the type. ``openai`` has a built-in one, the chat models of langchain-openai's profile
table (:mod:`.openai_profiles`), which the entry's ``models:`` extends (a new id) or overrides (the fields it sets).
``openai_compatible`` has only what the entry declares in ``models:``; without any, every model id is accepted and
works with the conservative defaults of :meth:`BaseModelProvider.default_profile`. Whenever there is a catalog, an
id outside it is rejected, so a typo fails at startup.

The API key (``credential_ref``) and proxy URL never appear in ``repr``, logs or errors raised from here:
:meth:`OpenAIProvider.redact_error` is the one way to turn an exception from the backend into text.
"""

from __future__ import annotations

import asyncio
import dataclasses
import functools
import importlib.util
import logging
import os
import re
import ssl
import threading
import urllib.request
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
from pydantic import Field, SecretStr

from ..embeddings.client import EmbeddingClient, EmbeddingPurpose
from ..exceptions import ConfigurationError, LLMClientError, ProviderCallError
from .base import (
    CONTEXT_OVERFLOW_PHRASES,
    OPENAI_CONTEXT_OVERFLOW_PHRASES,
    BaseModelProvider,
    ChatModelParams,
    EmbeddingModelProfile,
    ModelProfile,
    ModelRef,
    ProviderConfig,
    ResponseInfo,
    bind_tools,
    require_embedding_profile,
)
from .credentials import resolve_credential
from .openai_profiles import FAMILY, openai_catalog

logger = logging.getLogger(__name__)

OPENAI_BASE_URL = "https://api.openai.com/v1"
INSTALL_HINT = "pip install autolangchat[openai]"
# Backends that need no key still require the SDK to be given one.
PLACEHOLDER_API_KEY = "not-needed"
DISCOVERY_TIMEOUT_SECONDS = 10.0
_HEALTH_MAX_TOKENS = 16
_BEARER = re.compile(r"(?i)(bearer\s+)[^\s\"',;]+")
# ``finish_reason`` of a chat completion in the stop reasons the graph keys on (Bedrock Converse's vocabulary).
_STOP_REASONS = {
    "stop": "end_turn",
    "tool_calls": "tool_use",
    "function_call": "tool_use",
    "length": "max_tokens",
    "content_filter": "content_filtered",
}
# ``incomplete_details.reason`` of a Responses API response (no ``finish_reason`` there).
_INCOMPLETE_REASONS = {"max_output_tokens": "max_tokens", "content_filter": "content_filtered"}
# ``normalized_finish_reason`` that newer langchain-openai releases add to chat and Responses API messages alike.
_NORMALIZED_STOP_REASONS = {
    "stop": "end_turn",
    "tool_call": "tool_use",
    "length": "max_tokens",
    "content_filter": "content_filtered",
}


def _stop_reason(response_metadata: Mapping[str, Any]) -> str | None:
    """The response's stop reason in Converse's vocabulary, whichever API and langchain-openai release produced it.

    Newer releases normalize it; otherwise a Responses API response (it has a ``status``, and newer releases copy
    that into ``finish_reason``) is read from ``status``, and a chat completion from ``finish_reason``.
    """
    normalized = response_metadata.get("normalized_finish_reason")
    if isinstance(normalized, str) and normalized in _NORMALIZED_STOP_REASONS:
        return _NORMALIZED_STOP_REASONS[normalized]
    if "status" in response_metadata:
        return _responses_stop_reason(response_metadata)
    finish_reason = response_metadata.get("finish_reason")
    return _STOP_REASONS.get(finish_reason, finish_reason) if isinstance(finish_reason, str) else None


def _responses_stop_reason(response_metadata: Mapping[str, Any]) -> str | None:
    """Stop reason of a Responses API response, which langchain-openai uses for some models (e.g. gpt-6 with tools).

    A completed response is ``end_turn`` whether or not it asks for tools: its metadata does not say, and the graph
    runs tools from the message's tool calls, not from this value.
    """
    status = response_metadata.get("status")
    if status == "completed":
        return "end_turn"
    if status == "incomplete":
        details = response_metadata.get("incomplete_details")
        reason = details.get("reason") if isinstance(details, Mapping) else None
        return _INCOMPLETE_REASONS.get(reason, reason) if isinstance(reason, str) else None
    return None


def _langchain_openai_installed() -> bool:
    return importlib.util.find_spec("langchain_openai") is not None


def _environment_ca_bundle() -> str | None:
    """The CA bundle named by ``REQUESTS_CA_BUNDLE``, which httpx does not read (it reads ``SSL_CERT_FILE`` and
    ``SSL_CERT_DIR`` itself, and those win, so nothing is returned when either is set)."""
    if os.environ.get("SSL_CERT_FILE") or os.environ.get("SSL_CERT_DIR"):
        return None
    return os.environ.get("REQUESTS_CA_BUNDLE") or None


def _tls_verify(verify_ssl: bool, ca_bundle: str | None) -> Any:
    """The ``verify`` argument of an httpx client."""
    if verify_ssl and ca_bundle:
        return ssl.create_default_context(cafile=ca_bundle)
    return verify_ssl


def _bypasses_proxy(url: str) -> bool:
    """Whether ``NO_PROXY`` exempts the destination of ``url`` from the configured proxy.

    The destination is matched with its effective port, so both ``gateway.internal`` and ``gateway.internal:8000``
    entries apply.
    """
    parts = urlsplit(url)
    if not parts.hostname:
        return False
    port = parts.port or (443 if parts.scheme == "https" else 80)
    return bool(urllib.request.proxy_bypass_environment(f"{parts.hostname}:{port}"))


# (provider id, verify_ssl, ca_bundle, proxy) -> (secret headers, sync client, async client, loop of the async client)
_clients: dict[tuple, tuple[tuple[tuple[str, str], ...], httpx.Client, httpx.AsyncClient, Any]] = {}
_clients_lock = threading.Lock()


def _shared_clients(
    owner: str, verify_ssl: bool, ca_bundle: str | None, proxy: str | None, headers: tuple[tuple[str, str], ...] = ()
) -> tuple[httpx.Client, httpx.AsyncClient]:
    """httpx clients of provider ``owner``, reused across the chat models built for it.

    Each provider keeps its own clients (and connection pools), whatever TLS/proxy settings it shares with others.
    They are replaced when the provider's secret ``headers`` change (a rotated key), so the old secret is not kept;
    the old clients are not closed because chat models built earlier may still be using them. The async client is
    bound to the event loop it first runs in, so it is replaced when the running loop changes.
    """
    from openai import DEFAULT_TIMEOUT

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None
    key = (owner, verify_ssl, ca_bundle, proxy)

    def options() -> dict[str, Any]:
        return {
            "verify": _tls_verify(verify_ssl, ca_bundle),
            "proxy": proxy,
            "timeout": DEFAULT_TIMEOUT,
            # Secret headers are client-level, so a redirect to another origin would carry them along.
            "follow_redirects": False,
            "headers": dict(headers),
        }

    with _clients_lock:
        entry = _clients.get(key)
        if entry is None or entry[0] != headers:
            entry = (headers, httpx.Client(**options()), httpx.AsyncClient(**options()), loop)
        elif loop is not None and entry[3] is not loop:
            entry = (headers, entry[1], httpx.AsyncClient(**options()), loop)
        _clients[key] = entry
        return entry[1], entry[2]


@functools.lru_cache(maxsize=1)
def _redacting_chat_class() -> type:
    """``ChatOpenAI`` whose failures are raised as :class:`ProviderCallError`, without credentials or chain.

    Every caller of the model (the graph, the titler, the summarizer, the feedback synthesizer) then sees only the
    redacted error, whether it logs or returns it.
    """
    from langchain_openai import ChatOpenAI

    class RedactingChatOpenAI(ChatOpenAI):
        error_redactor: Any = Field(default=None, exclude=True, repr=False)

        def _redacted(self, exc: Exception) -> Exception:
            if isinstance(exc, ProviderCallError) or self.error_redactor is None:
                return exc
            code = getattr(exc, "code", None)
            status = getattr(exc, "status_code", None)
            return ProviderCallError(
                self.error_redactor(exc),
                code=code if isinstance(code, str) else None,
                status_code=status if isinstance(status, int) else None,
            )

        def _generate(self, *args: Any, **kwargs: Any) -> Any:
            try:
                return super()._generate(*args, **kwargs)
            except Exception as exc:
                raise self._redacted(exc) from None

        async def _agenerate(self, *args: Any, **kwargs: Any) -> Any:
            try:
                return await super()._agenerate(*args, **kwargs)
            except Exception as exc:
                raise self._redacted(exc) from None

        def _stream(self, *args: Any, **kwargs: Any) -> Any:
            try:
                yield from super()._stream(*args, **kwargs)
            except Exception as exc:
                raise self._redacted(exc) from None

        async def _astream(self, *args: Any, **kwargs: Any) -> Any:
            try:
                async for chunk in super()._astream(*args, **kwargs):
                    yield chunk
            except Exception as exc:
                raise self._redacted(exc) from None

    return RedactingChatOpenAI


class OpenAIEmbeddings(EmbeddingClient):
    """Embeddings through the ``/embeddings`` endpoint of the OpenAI API or an OpenAI-compatible gateway.

    ``client`` is an ``openai.AsyncOpenAI``; ``redact`` turns its errors into text without credentials.
    """

    def __init__(self, client: Any, profile: EmbeddingModelProfile, redact: Callable[[BaseException], str]):
        super().__init__(profile)
        self._client = client
        self._redact = redact

    async def _embed(self, texts: list[str], purpose: EmbeddingPurpose) -> list[list[float]]:
        extra = {"dimensions": self.dimensions} if self.profile.request_dimensions else {}
        response = await self._client.embeddings.create(model=self.model_id, input=texts, **extra)
        return [item.embedding for item in sorted(response.data, key=lambda item: item.index)]

    def _describe_error(self, exc: BaseException) -> str:
        return self._redact(exc)

    def _is_retryable(self, exc: BaseException) -> bool:
        """Connection errors, timeouts, throttling and server errors; not a rejected key or request."""
        status = getattr(exc, "status_code", None)
        return not isinstance(status, int) or status in (408, 409, 429) or status >= 500

    def _is_authentication_error(self, exc: BaseException) -> bool:
        return getattr(exc, "status_code", None) in (401, 403)


class OpenAIProvider(BaseModelProvider):
    """``openai`` / ``openai_compatible`` provider; ``settings`` (a ``ChatConfig``) is not needed."""

    supports_embeddings = True

    def __init__(self, config: ProviderConfig, settings: Any = None):
        super().__init__(config)
        self.type = config.type
        self._config = config
        if not _langchain_openai_installed():
            raise ConfigurationError(
                f"LLM provider '{config.id}' (type '{config.type}') needs the optional langchain-openai package. "
                f"Install it with: {INSTALL_HINT}"
            )
        self._base_url = config.base_url or (OPENAI_BASE_URL if config.type == "openai" else None)
        if not self._base_url:
            raise ConfigurationError(f"LLM provider '{config.id}' (type '{config.type}') needs a base_url")
        bundle = self._ca_bundle
        if bundle and not Path(bundle).is_file():
            raise ConfigurationError(f"LLM provider '{config.id}': the file named by REQUESTS_CA_BUNDLE does not exist")
        self._api_key = self._resolve_api_key()
        self._catalog = self._build_catalog()

    def __repr__(self) -> str:
        return f"{type(self).__name__}(id={self.id!r}, type={self.type!r})"

    def _resolve_api_key(self) -> SecretStr:
        if self._config.credential is not None:
            return self._config.credential
        if self._config.type == "openai":
            try:
                secret = resolve_credential("env:OPENAI_API_KEY")
            except ConfigurationError:
                raise ConfigurationError(
                    f"LLM provider '{self.id}' (type 'openai') has no API key: set credential_ref to "
                    "'env:<VAR>', or set OPENAI_API_KEY"
                ) from None
            assert secret is not None
            return secret
        return SecretStr(PLACEHOLDER_API_KEY)

    @property
    def base_url(self) -> str:
        return self._base_url

    @property
    def catalog_label(self) -> str:
        if self.type == "openai":
            return f"OpenAI model (langchain-openai's catalog or the models list of provider '{self.id}')"
        return f"model declared in the models list of provider '{self.id}'"

    # -- connection ---------------------------------------------------------------------------------------------

    @property
    def _proxy(self) -> str | None:
        proxy = self._config.proxy
        return None if proxy and _bypasses_proxy(self._base_url) else proxy

    @property
    def _ca_bundle(self) -> str | None:
        """The environment's CA bundle (``REQUESTS_CA_BUNDLE``); TLS trust is the deployment's, not the entry's."""
        return _environment_ca_bundle() if self._config.verify_ssl else None

    def _custom_clients_needed(self) -> bool:
        return bool(not self._config.verify_ssl or self._ca_bundle or self._proxy or self._config.secret_headers)

    def _http_clients(self) -> dict[str, Any]:
        """``ChatOpenAI`` client arguments; empty when the SDK defaults (which honor ``HTTPS_PROXY``) are enough.

        Secret headers (``env:<VAR>`` header values) are set on the httpx clients, not in ``default_headers``,
        because ``ChatOpenAI`` shows its ``default_headers`` in ``repr``.
        """
        if not self._custom_clients_needed():
            return {}
        headers = tuple(sorted(self._secret_headers().items()))
        client, async_client = _shared_clients(self.id, self._config.verify_ssl, self._ca_bundle, self._proxy, headers)
        # Our clients are user-owned: no socket-option transport on top (it would also warn about shadowing proxies).
        return {"http_client": client, "http_async_client": async_client, "http_socket_options": ()}

    def _secret_headers(self) -> dict[str, str]:
        return {name: value.get_secret_value() for name, value in self._config.secret_headers.items()}

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._api_key.get_secret_value()}",
            **self._config.headers,
            **self._secret_headers(),
        }

    # -- chat models --------------------------------------------------------------------------------------------

    def chat_model_kwargs(self, ref: ModelRef, params: ChatModelParams) -> dict[str, Any]:
        """The ``ChatOpenAI(**kwargs)`` payload for ``ref`` without the API key, secret headers and HTTP clients.

        Parameters the model's profile says it rejects are dropped, and ``max_tokens`` is clamped to its output cap.
        """
        profile = self.get_profile(ref) or self.default_profile(ref)
        config = self._config
        kwargs: dict[str, Any] = {"model": ref.model_id, "base_url": self._base_url, "stream_usage": True}
        if params.max_tokens is not None:
            cap = profile.max_output_tokens
            kwargs["max_tokens"] = min(params.max_tokens, cap) if cap else params.max_tokens
        if params.temperature is not None and profile.supports_temperature:
            kwargs["temperature"] = params.temperature
        if params.top_p is not None and profile.supports_top_p:
            kwargs["top_p"] = params.top_p
        timeout = config.timeout if config.timeout is not None else params.read_timeout
        if timeout is not None:
            kwargs["timeout"] = timeout
        if config.max_retries is not None:
            kwargs["max_retries"] = config.max_retries
        if config.headers:
            kwargs["default_headers"] = dict(config.headers)
        if config.organization:
            kwargs["organization"] = config.organization
        return kwargs

    def build_chat_model(self, ref: ModelRef, params: ChatModelParams, tools: list[Any] | None = None) -> Any:
        kwargs = self.chat_model_kwargs(ref, params)
        # Never log the full kwargs next to the key.
        logger.debug(
            "Building ChatOpenAI: provider=%s model=%s max_tokens=%s", self.id, ref.model_id, kwargs.get("max_tokens")
        )
        llm = _redacting_chat_class()(
            api_key=self._api_key, error_redactor=self.redact_error, **self._http_clients(), **kwargs
        )
        return bind_tools(llm, ref.model_id, tools, self.capabilities(ref).tool_calling, logger)

    # -- embeddings ---------------------------------------------------------------------------------------------

    def build_embeddings(self, ref: ModelRef) -> EmbeddingClient:
        return OpenAIEmbeddings(self._async_sdk_client(), require_embedding_profile(self, ref), self.redact_error)

    def _async_sdk_client(self) -> Any:
        """An ``openai.AsyncOpenAI`` with the same endpoint, key, headers, TLS and proxy settings as the chat models."""
        from openai import AsyncOpenAI

        config = self._config
        kwargs: dict[str, Any] = {"api_key": self._api_key.get_secret_value(), "base_url": self._base_url}
        if config.organization:
            kwargs["organization"] = config.organization
        if config.headers:
            kwargs["default_headers"] = dict(config.headers)
        if config.timeout is not None:
            kwargs["timeout"] = config.timeout
        if config.max_retries is not None:
            kwargs["max_retries"] = config.max_retries
        clients = self._http_clients()
        if clients:
            kwargs["http_client"] = clients["http_async_client"]
        return AsyncOpenAI(**kwargs)

    # -- catalog ------------------------------------------------------------------------------------------------

    def _build_catalog(self) -> tuple[ModelProfile, ...]:
        """``openai``: the packaged catalog with the declared models merged in; ``openai_compatible``: the declared ones."""
        declared = self._config.models
        if self.type != "openai":
            return declared
        catalog = {profile.ref.model_id: profile for profile in openai_catalog(self.id)}
        for profile in declared:
            model_id = profile.ref.model_id
            packaged = catalog.get(model_id)
            if packaged is None:
                catalog[model_id] = profile if profile.family else dataclasses.replace(profile, family=FAMILY)
                continue
            fields = self._config.model_fields.get(model_id, frozenset())
            catalog[model_id] = dataclasses.replace(packaged, **{name: getattr(profile, name) for name in fields})
        return tuple(sorted(catalog.values(), key=lambda profile: profile.ref.model_id))

    def list_models(self) -> list[ModelProfile]:
        return list(self._catalog)

    async def discover_models(self) -> set[str] | None:
        """Ids served by ``GET <base_url>/models``; ``None`` when discovery is off or anything goes wrong."""
        if not self._config.discovery:
            return None
        url = f"{self._base_url.rstrip('/')}/models"
        try:
            async with httpx.AsyncClient(
                verify=_tls_verify(self._config.verify_ssl, self._ca_bundle),
                proxy=self._proxy,
                timeout=DISCOVERY_TIMEOUT_SECONDS,
                follow_redirects=False,
            ) as client:
                response = await client.get(url, headers=self._headers())
                response.raise_for_status()
                data = response.json().get("data")
            ids = {item["id"] for item in data if isinstance(item, dict) and isinstance(item.get("id"), str)}
        except Exception as exc:
            logger.warning(
                "Model discovery failed for provider '%s'; using the declared models: %s",
                self.id,
                self.redact_error(exc),
            )
            return None
        return ids

    async def health(self, ref: ModelRef) -> None:
        from langchain_core.messages import HumanMessage

        llm = self.build_chat_model(ref, ChatModelParams(max_tokens=_HEALTH_MAX_TOKENS))
        try:
            await llm.ainvoke([HumanMessage(content="Hello")])
        except Exception as exc:
            raise LLMClientError(
                f"Provider '{self.id}' did not serve model '{ref.model_id}': {self.redact_error(exc)}"
            ) from None

    # -- normalization ------------------------------------------------------------------------------------------

    def is_context_overflow(self, exc: BaseException) -> bool:
        phrases = CONTEXT_OVERFLOW_PHRASES + OPENAI_CONTEXT_OVERFLOW_PHRASES
        current: BaseException | None = exc
        for _ in range(4):
            if current is None:
                return False
            if getattr(current, "code", None) == "context_length_exceeded":
                return True
            message = str(current).lower()
            if any(phrase in message for phrase in phrases):
                return True
            current = current.__cause__
        return False

    def response_info(self, ref: ModelRef, response_metadata: Mapping[str, Any]) -> ResponseInfo:
        """The stop reason as a Converse stop reason, and the response's model name when it can be trusted.

        An ``openai`` provider always keeps the requested id: OpenAI answers an alias such as ``gpt-4o`` with a dated
        snapshot (``gpt-4o-2024-08-06``), and usage and prices are keyed by the model the administrator chose. An
        ``openai_compatible`` gateway may answer with a different name (a dated snapshot, a routed alias); that is
        used for usage and pricing only when the entry declares it, otherwise the requested id stays.
        """
        stop_reason = _stop_reason(response_metadata)
        name = response_metadata.get("model_name") or response_metadata.get("model")
        declared = (
            self.type != "openai" and isinstance(name, str) and self.get_profile(ModelRef(self.id, name)) is not None
        )
        return ResponseInfo(model_id=name if declared else None, stop_reason=stop_reason)

    def normalize_usage(self, usage_metadata: Any) -> dict[str, int]:
        """Token counts the backend reported; ``{}`` (unknown, not zero) when it reported neither input nor output."""
        usage = super().normalize_usage(usage_metadata)
        counts = {key: value for key, value in usage.items() if isinstance(value, int) and not isinstance(value, bool)}
        if "input_tokens" not in counts and "output_tokens" not in counts:
            return {}
        return {key: value for key, value in counts.items() if value >= 0}

    def redact_error(self, exc: BaseException) -> str:
        """``exc`` and its causes as one line, without the API key, bearer tokens or the proxy URL."""
        if isinstance(exc, ProviderCallError):
            return str(exc)  # already redacted where the call failed
        parts: list[str] = []
        current: BaseException | None = exc
        while current is not None and len(parts) < 3:
            text = str(current).strip()
            parts.append(f"{type(current).__name__}: {text}" if text else type(current).__name__)
            current = current.__cause__
        message = "; caused by ".join(parts)
        secrets = [self._api_key.get_secret_value(), *self._secret_headers().values()]
        for secret in secrets:
            if secret and secret != PLACEHOLDER_API_KEY:
                message = message.replace(secret, "***")
        if self._config.proxy:
            message = message.replace(self._config.proxy, "<proxy>")
        message = _BEARER.sub(r"\1***", message)
        if "CERTIFICATE_VERIFY_FAILED" in message:
            host = urlsplit(self._base_url).hostname
            message += (
                f". Hint: the TLS certificate of {host} is not trusted: point REQUESTS_CA_BUNDLE (or SSL_CERT_FILE) "
                f"at the CA file, and check whether {host} must be in NO_PROXY (a proxy may re-sign the connection)"
            )
        return message
