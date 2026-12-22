"""XMGPLAT-12421 -- the OpenAI / OpenAI-compatible adapter (unit level)."""

from __future__ import annotations

import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from pydantic import SecretStr

from autolangchat.exceptions import ConfigurationError, LLMClientError
from autolangchat.providers import ChatModelParams, ModelProfile, ModelRef, ProviderConfig, ProviderRegistry
from autolangchat.providers import openai as openai_module
from autolangchat.providers.bedrock import BedrockProvider
from autolangchat.providers.openai import OPENAI_BASE_URL, OpenAIProvider

KEY = "sk-test-0123456789"
BEDROCK = {
    "id": "bedrock",
    "type": "bedrock",
    "region": "us-east-1",
    "default": True,
    "default_model": "us.anthropic.claude-sonnet-5",
}
LLAMA = ModelProfile(
    ref=ModelRef("local", "llama"),
    max_input_tokens=131072,
    max_output_tokens=4096,
    supports_top_p=False,
)
REASONER = ModelProfile(
    ref=ModelRef("local", "reasoner"), supports_temperature=False, supports_top_p=False, tool_calling=False
)


def _config(**overrides) -> ProviderConfig:
    values = {
        "id": "local",
        "type": "openai_compatible",
        "base_url": "http://gateway.internal/v1",
        "credential": SecretStr(KEY),
        "discovery": False,
        "default_model": "llama",
        "models": (LLAMA, REASONER),
    }
    return ProviderConfig(**(values | overrides))


def _provider(**overrides) -> OpenAIProvider:
    return OpenAIProvider(_config(**overrides))


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    for name in ("OPENAI_API_KEY", "NO_PROXY", "no_proxy", "REQUESTS_CA_BUNDLE", "SSL_CERT_FILE", "SSL_CERT_DIR"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)  # keeps the repo's .env.test out of credential lookups
    monkeypatch.setattr(openai_module, "_clients", {})


class TestConstruction:
    def test_both_types_are_registered(self):
        registry = ProviderRegistry.from_configs(
            [_config(), _config(id="oai", type="openai", base_url=None, models=())]
        )
        assert isinstance(registry.get("local"), OpenAIProvider)
        assert registry.get("oai").type == "openai"
        assert registry.get("local").supports_embeddings is True

    def test_openai_defaults_its_base_url(self):
        provider = _provider(type="openai", base_url=None, organization="org-1")
        assert provider.base_url == OPENAI_BASE_URL
        assert provider.chat_model_kwargs(ModelRef("local", "m"), ChatModelParams())["organization"] == "org-1"

    def test_openai_compatible_needs_a_base_url(self):
        with pytest.raises(ConfigurationError, match="needs a base_url"):
            _provider(base_url=None)

    def test_a_missing_optional_dependency_fails_with_the_install_hint(self, monkeypatch):
        monkeypatch.setattr(openai_module, "_langchain_openai_installed", lambda: False)
        with pytest.raises(ConfigurationError, match=r"langchain-openai.*pip install autolangchat\[openai\]"):
            _provider()
        with pytest.raises(ConfigurationError, match="langchain-openai"):
            ProviderRegistry.from_configs([_config()])

    def test_openai_without_a_key_fails_and_compatible_does_not_need_one(self, monkeypatch):
        with pytest.raises(ConfigurationError, match="has no API key"):
            _provider(type="openai", base_url=None, credential=None)
        monkeypatch.setenv("OPENAI_API_KEY", "sk-from-env")
        assert _provider(type="openai", base_url=None, credential=None)._api_key.get_secret_value() == "sk-from-env"
        assert _provider(credential=None)._api_key.get_secret_value() == openai_module.PLACEHOLDER_API_KEY

    def test_a_missing_requests_ca_bundle_file_fails(self, tmp_path, monkeypatch):
        monkeypatch.setenv("REQUESTS_CA_BUNDLE", str(tmp_path / "missing.pem"))
        with pytest.raises(ConfigurationError, match="REQUESTS_CA_BUNDLE does not exist"):
            _provider()
        _provider(verify_ssl=False)  # not consulted without verification

    def test_the_key_is_not_in_repr(self):
        provider = _provider()
        assert KEY not in repr(provider) and KEY not in repr(provider._config)


class TestChatModelKwargs:
    def _kwargs(self, model="llama", **params):
        return _provider().chat_model_kwargs(ModelRef("local", model), ChatModelParams(**params))

    def test_max_tokens_is_clamped_to_the_output_cap(self):
        assert self._kwargs(max_tokens=100_000)["max_tokens"] == 4096
        assert self._kwargs(max_tokens=100)["max_tokens"] == 100
        assert "max_tokens" not in self._kwargs()

    def test_unsupported_sampling_parameters_are_dropped(self):
        kwargs = self._kwargs(temperature=0.3, top_p=0.9)
        assert kwargs["temperature"] == 0.3 and "top_p" not in kwargs
        kwargs = self._kwargs("reasoner", temperature=0.3, top_p=0.9)
        assert "temperature" not in kwargs and "top_p" not in kwargs

    def test_an_undeclared_model_uses_the_default_profile_without_clamping(self):
        kwargs = self._kwargs("undeclared", max_tokens=100_000, temperature=0.5, top_p=0.9)
        assert (kwargs["max_tokens"], kwargs["temperature"], kwargs["top_p"]) == (100_000, 0.5, 0.9)

    def test_connection_options(self):
        provider = _provider(timeout=12.5, max_retries=0, headers={"X-Team": "a"})
        kwargs = provider.chat_model_kwargs(ModelRef("local", "llama"), ChatModelParams(read_timeout=300))
        assert (kwargs["timeout"], kwargs["max_retries"], kwargs["default_headers"]) == (12.5, 0, {"X-Team": "a"})
        assert kwargs["stream_usage"] is True and kwargs["base_url"] == "http://gateway.internal/v1"

    def test_the_read_timeout_applies_without_a_provider_timeout(self):
        assert self._kwargs(read_timeout=300)["timeout"] == 300
        assert "timeout" not in self._kwargs()

    def test_kwargs_never_carry_the_key(self):
        assert KEY not in repr(self._kwargs(max_tokens=10))

    def test_secret_headers_reach_the_client_but_not_the_kwargs(self):
        provider = _provider(headers={"X-Team": "a"}, secret_headers={"api-key": SecretStr("hdr-s3cret-value")})
        kwargs = provider.chat_model_kwargs(ModelRef("local", "llama"), ChatModelParams())
        assert kwargs["default_headers"] == {"X-Team": "a"}

        llm = provider.build_chat_model(ModelRef("local", "llama"), ChatModelParams())
        assert llm.default_headers == {"X-Team": "a"} and "hdr-s3cret-value" not in repr(llm)
        assert llm.http_client.headers["api-key"] == "hdr-s3cret-value"
        assert llm.http_async_client.headers["api-key"] == "hdr-s3cret-value"

    def test_the_built_model_is_a_chat_openai_bound_to_tools_when_supported(self):
        provider = _provider()
        tool = {"type": "function", "function": {"name": "t", "parameters": {"type": "object", "properties": {}}}}
        llm = provider.build_chat_model(ModelRef("local", "llama"), ChatModelParams(max_tokens=50), [tool])
        assert llm.bound.model_name == "llama" and llm.kwargs["tools"]
        unbound = provider.build_chat_model(ModelRef("local", "reasoner"), ChatModelParams(), [tool])
        assert unbound.model_name == "reasoner"
        assert KEY not in repr(llm)


class TestHttpClients:
    def test_redirects_are_never_followed_because_secret_headers_travel_with_them(self):
        sync, async_client = openai_module._shared_clients("local", False, None, None, (("api-key", "s3cret"),))
        assert sync.follow_redirects is False and async_client.follow_redirects is False

    def test_a_rotated_secret_header_replaces_that_providers_clients(self):
        first = openai_module._shared_clients("local", True, None, None, (("api-key", "old"),))
        second = openai_module._shared_clients("local", True, None, None, (("api-key", "new"),))

        assert first[0] is not second[0]
        assert list(openai_module._clients) == [("local", True, None, None)]
        assert openai_module._clients[("local", True, None, None)][0] == (("api-key", "new"),)

    def test_providers_sharing_tls_settings_keep_their_own_clients(self):
        one = openai_module._shared_clients("one", True, None, None, (("api-key", "k1"),))
        two = openai_module._shared_clients("two", True, None, None, (("api-key", "k2"),))
        again = openai_module._shared_clients("one", True, None, None, (("api-key", "k1"),))

        assert one[0] is not two[0]
        assert again == one  # alternating calls reuse each provider's pool
        assert len(openai_module._clients) == 2

    def test_defaults_use_the_sdk_clients(self):
        assert _provider()._http_clients() == {}

    def test_tls_and_proxy_settings_share_clients(self, monkeypatch):
        created = []

        def fake_clients(owner, verify_ssl, ca_bundle, proxy, headers):
            created.append((owner, verify_ssl, ca_bundle, proxy))
            return "sync", "async"

        monkeypatch.setattr(openai_module, "_shared_clients", fake_clients)
        assert _provider(verify_ssl=False)._http_clients() == {
            "http_client": "sync",
            "http_async_client": "async",
            "http_socket_options": (),
        }
        _provider(proxy="http://proxy.internal:911")._http_clients()
        assert created == [("local", False, None, None), ("local", True, None, "http://proxy.internal:911")]

    def test_requests_ca_bundle_is_honored_because_httpx_ignores_it(self, tmp_path, monkeypatch):
        bundle = tmp_path / "ca.pem"
        bundle.write_text("pem")
        seen = []
        monkeypatch.setattr(openai_module, "_shared_clients", lambda *args: seen.append(args) or ("s", "a"))
        monkeypatch.setenv("REQUESTS_CA_BUNDLE", str(bundle))

        assert _provider()._http_clients()["http_client"] == "s"
        assert seen == [("local", True, str(bundle), None, ())]

    def test_httpxs_own_variables_take_precedence(self, tmp_path, monkeypatch):
        bundle = tmp_path / "ca.pem"
        bundle.write_text("pem")
        monkeypatch.setenv("REQUESTS_CA_BUNDLE", str(bundle))
        monkeypatch.setenv("SSL_CERT_FILE", str(bundle))
        assert _provider()._http_clients() == {}

    def test_no_proxy_exempts_the_gateway_host(self, monkeypatch):
        provider = _provider(proxy="http://proxy.internal:911")
        assert provider._proxy == "http://proxy.internal:911"
        monkeypatch.setenv("NO_PROXY", "gateway.internal")
        monkeypatch.setenv("no_proxy", "gateway.internal")
        assert provider._proxy is None and provider._http_clients() == {}

    @pytest.mark.parametrize(
        "base_url,no_proxy,bypassed",
        [
            ("http://gateway.internal:8000/v1", "gateway.internal:8000", True),
            ("http://gateway.internal:8000/v1", "gateway.internal:9000", False),
            ("http://gateway.internal:8000/v1", "gateway.internal", True),
            ("http://gateway.internal:8000/v1", ".internal", True),
            ("https://gateway.internal/v1", "gateway.internal:443", True),
            ("https://gateway.internal/v1", "gateway.internal:8443", False),
            ("http://gateway.internal/v1", "gateway.internal:80", True),
            ("http://gateway.internal/v1", "other.internal", False),
        ],
    )
    def test_no_proxy_entries_are_matched_with_the_destination_port(self, base_url, no_proxy, bypassed, monkeypatch):
        monkeypatch.setenv("NO_PROXY", no_proxy)
        monkeypatch.setenv("no_proxy", no_proxy)  # urllib prefers the lower-case spelling
        provider = _provider(base_url=base_url, proxy="http://proxy.internal:911")
        assert (provider._proxy is None) is bypassed

    def test_clients_are_reused_and_configured(self):
        first = openai_module._shared_clients("local", False, None, "http://proxy.internal:911")
        second = openai_module._shared_clients("local", False, None, "http://proxy.internal:911")
        other = openai_module._shared_clients("local", True, None, None)
        assert first == second and first[0] is not other[0]
        assert isinstance(first[0], httpx.Client) and isinstance(first[1], httpx.AsyncClient)


class TestCatalog:
    def test_declared_models_are_the_catalog(self):
        provider = _provider()
        assert [profile.ref.model_id for profile in provider.list_models()] == ["llama", "reasoner"]
        assert provider.get_profile(ModelRef("local", "llama")) is LLAMA
        assert provider.accepts_model(ModelRef("local", "llama"))
        assert not provider.accepts_model(ModelRef("local", "other"))
        assert "models list of provider 'local'" in provider.catalog_label

    def test_without_a_catalog_any_model_works_with_conservative_defaults(self):
        provider = _provider(models=())
        ref = ModelRef("local", "anything")
        assert provider.accepts_model(ref) and provider.get_profile(ref) is None
        assert provider.default_profile(ref).is_default
        assert provider.capabilities(ref).tool_calling is True

    def test_capabilities_come_from_the_profile(self):
        caps = _provider().capabilities(ModelRef("local", "llama"))
        assert (caps.max_input_tokens, caps.max_output_tokens, caps.prompt_caching) == (131072, 4096, False)

    def test_no_inference_profile_retry(self):
        assert _provider().retry_ref_for_error(ModelRef("local", "llama"), Exception("anything")) is None

    def test_embeddings_need_an_embedding_profile(self):
        with pytest.raises(ConfigurationError, match="has no embedding profile.*embedding_models"):
            _provider().build_embeddings(ModelRef("local", "llama"))


class TestOpenAICatalogProvider:
    """An ``openai`` provider: langchain-openai's catalog, strict ids, and kwargs built from each model's profile."""

    @staticmethod
    def _oai(**overrides) -> OpenAIProvider:
        return _provider(id="oai", type="openai", base_url=None, models=(), **overrides)

    def _kwargs(self, model, **params):
        return self._oai().chat_model_kwargs(ModelRef("oai", model), ChatModelParams(**params))

    def test_a_standard_model_keeps_sampling_and_is_clamped_to_its_output_cap(self):
        kwargs = self._kwargs("gpt-4o", max_tokens=100_000, temperature=0.3, top_p=0.9)
        assert (kwargs["max_tokens"], kwargs["temperature"], kwargs["top_p"]) == (16384, 0.3, 0.9)
        assert kwargs["model"] == "gpt-4o" and kwargs["base_url"] == OPENAI_BASE_URL

    @pytest.mark.parametrize("model,cap", [("o3", 100_000), ("gpt-5", 128_000), ("gpt-5.1", 128_000)])
    def test_a_reasoning_model_drops_sampling_and_is_clamped_to_its_output_cap(self, model, cap):
        kwargs = self._kwargs(model, max_tokens=1_000_000, temperature=0.3, top_p=0.9)
        assert kwargs["max_tokens"] == cap
        assert "temperature" not in kwargs and "top_p" not in kwargs

    def test_the_catalog_is_strict_and_bound_to_the_provider(self):
        provider = self._oai()
        assert provider.accepts_model(ModelRef("oai", "gpt-4o"))
        assert not provider.accepts_model(ModelRef("oai", "gpt-4o-typo"))
        assert not provider.accepts_model(ModelRef("oai", "text-embedding-3-small"))
        assert {profile.ref.provider_id for profile in provider.list_models()} == {"oai"}
        assert "langchain-openai's catalog" in provider.catalog_label
        assert provider.capabilities(ModelRef("oai", "o3")).temperature is False


class TestContextOverflow:
    @pytest.mark.parametrize(
        "message",
        [
            "Error code: 400 - {'error': {'code': 'context_length_exceeded'}}",
            "This model's maximum context length is 8192 tokens. However, your messages resulted in 9000 tokens.",
            "Please reduce the length of the messages or completion.",
            "Input length 9000 exceeds the maximum input length 8192",
            "litellm.ContextWindowExceededError: too long",
            "prompt is too long: 250000 tokens > 200000 maximum",
            "Input is too long for requested model",
        ],
    )
    def test_overflow_errors_are_recognized(self, message):
        assert _provider().is_context_overflow(Exception(message))

    def test_the_error_code_and_cause_chain_are_checked(self):
        assert _provider().is_context_overflow(SimpleNamespace_error(code="context_length_exceeded"))
        wrapper = RuntimeError("request failed")
        wrapper.__cause__ = Exception("maximum context length is 10")
        assert _provider().is_context_overflow(wrapper)

    @pytest.mark.parametrize(
        "message",
        [
            "Incorrect API key provided",
            "Connection error.",
            "Rate limit reached",
            "The context window feature is not enabled for this key",
            "Please reduce the length of your request rate",
        ],
    )
    def test_other_errors_are_not_overflow(self, message):
        assert not _provider().is_context_overflow(Exception(message))


def SimpleNamespace_error(**attrs) -> Exception:
    exc = Exception("bad request")
    for name, value in attrs.items():
        setattr(exc, name, value)
    return exc


class TestUsage:
    def test_reported_usage_is_normalized(self):
        usage = _provider().normalize_usage(
            {"input_tokens": 10, "output_tokens": 4, "input_token_details": {"cache_read": 6}}
        )
        assert usage["input_tokens"] == 10 and usage["output_tokens"] == 4 and usage["cache_read_tokens"] == 6

    @pytest.mark.parametrize("raw", [None, {}, {"input_tokens": None, "output_tokens": None}])
    def test_missing_usage_is_unknown_not_zero(self, raw):
        assert _provider().normalize_usage(raw) == {}

    def test_a_partially_reported_usage_keeps_the_valid_counts(self):
        assert _provider().normalize_usage({"input_tokens": 7, "output_tokens": None}) == {"input_tokens": 7}


class TestSecretsInErrors:
    def test_redact_error_removes_the_key_bearer_tokens_and_proxy(self):
        provider = _provider(proxy="http://proxy.internal:911")
        cause = ConnectionError(f"proxy http://proxy.internal:911 refused; Authorization: Bearer {KEY}")
        exc = RuntimeError(f"failed with key {KEY}")
        exc.__cause__ = cause
        text = provider.redact_error(exc)
        assert KEY not in text and "proxy.internal" not in text and "Bearer ***" in text
        assert text.startswith("RuntimeError: failed with key ***")

    def test_secret_headers_are_redacted_and_certificate_errors_get_a_hint(self):
        provider = _provider(secret_headers={"api-key": SecretStr("hdr-s3cret-value")})
        exc = RuntimeError("401 api-key hdr-s3cret-value; [SSL: CERTIFICATE_VERIFY_FAILED] unable to get local issuer")
        text = provider.redact_error(exc)

        assert "hdr-s3cret-value" not in text
        assert "point REQUESTS_CA_BUNDLE (or SSL_CERT_FILE) at the CA file" in text
        assert "gateway.internal must be in NO_PROXY" in text

    @pytest.mark.asyncio
    async def test_health_errors_are_redacted(self, monkeypatch):
        provider = _provider()
        llm = MagicMock()

        async def fail(_messages):
            raise RuntimeError(f"401 for key {KEY}")

        llm.ainvoke = fail
        monkeypatch.setattr(provider, "build_chat_model", lambda *args, **kwargs: llm)
        with pytest.raises(LLMClientError) as excinfo:
            await provider.health(ModelRef("local", "llama"))
        assert KEY not in str(excinfo.value) and "Provider 'local' did not serve model 'llama'" in str(excinfo.value)


class TestDiscovery:
    @pytest.fixture
    def serve(self, monkeypatch):
        """Route the adapter's discovery request to ``handler`` and return the requests it saw."""
        seen: list[httpx.Request] = []
        real = httpx.AsyncClient

        def install(handler):
            def respond(request):
                seen.append(request)
                return handler(request)

            monkeypatch.setattr(
                httpx,
                "AsyncClient",
                lambda **kwargs: real(**kwargs, transport=httpx.MockTransport(respond)),
            )
            return seen

        return install

    @pytest.mark.asyncio
    async def test_discovery_is_off_by_default(self, serve):
        seen = serve(lambda request: httpx.Response(200, json={"data": []}))
        assert await _provider().discover_models() is None
        assert seen == []

    @pytest.mark.asyncio
    async def test_a_redirect_is_not_followed_so_the_headers_stay_with_the_gateway(self, serve):
        seen = serve(lambda request: httpx.Response(302, headers={"location": "https://elsewhere.example.com/models"}))
        provider = _provider(discovery=True, secret_headers={"api-key": SecretStr("hdr-s3cret-value")})

        assert await provider.discover_models() is None
        assert [request.url.host for request in seen] == ["gateway.internal"]

    @pytest.mark.asyncio
    async def test_served_ids_are_returned(self, serve):
        seen = serve(lambda request: httpx.Response(200, json={"data": [{"id": "llama"}, {"id": "other"}, {"x": 1}]}))
        provider = _provider(
            discovery=True, headers={"X-Team": "a"}, secret_headers={"api-key": SecretStr("hdr-s3cret-value")}
        )
        assert await provider.discover_models() == {"llama", "other"}
        assert seen[0].headers["api-key"] == "hdr-s3cret-value"
        assert str(seen[0].url) == "http://gateway.internal/v1/models"
        assert seen[0].headers["Authorization"] == f"Bearer {KEY}" and seen[0].headers["X-Team"] == "a"

    @pytest.mark.asyncio
    async def test_the_served_ids_filter_an_openai_catalog_to_what_the_key_can_use(self, serve):
        served = [{"id": "gpt-4o"}, {"id": "o3"}, {"id": "my-fine-tune"}, {"id": "text-embedding-3-small"}]
        seen = serve(lambda request: httpx.Response(200, json={"data": served}))
        provider = _provider(id="oai", type="openai", base_url=None, models=(), discovery=True)

        ids = await provider.discover_models()

        assert str(seen[0].url) == f"{OPENAI_BASE_URL}/models"
        catalog = {profile.ref.model_id for profile in provider.list_models()}
        assert catalog & ids == {"gpt-4o", "o3"}  # neither an unknown id nor a non-chat model is offered

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "handler",
        [
            lambda request: httpx.Response(500, text="boom"),
            lambda request: httpx.Response(200, json={"models": []}),
            lambda request: httpx.Response(200, text="not json"),
        ],
    )
    async def test_any_failure_degrades_to_none_without_leaking_the_key(self, serve, handler, caplog):
        serve(handler)
        with caplog.at_level(logging.WARNING):
            assert await _provider(discovery=True).discover_models() is None
        assert "using the declared models" in caplog.text and KEY not in caplog.text

    @pytest.mark.asyncio
    async def test_a_connection_failure_degrades_to_none(self, serve):
        def refuse(request):
            raise httpx.ConnectError("refused", request=request)

        serve(refuse)
        assert await _provider(discovery=True).discover_models() is None


class TestResponseInfo:
    REF = ModelRef("local", "llama")

    @pytest.mark.parametrize(
        "finish_reason,stop_reason",
        [
            ("stop", "end_turn"),
            ("tool_calls", "tool_use"),
            ("function_call", "tool_use"),
            ("length", "max_tokens"),
            ("content_filter", "content_filtered"),
            ("custom", "custom"),
        ],
    )
    def test_finish_reasons_become_converse_stop_reasons(self, finish_reason, stop_reason):
        info = _provider().response_info(self.REF, {"finish_reason": finish_reason})
        assert info.stop_reason == stop_reason

    def test_missing_finish_reason_is_unknown(self):
        assert _provider().response_info(self.REF, {}).stop_reason is None

    @pytest.mark.parametrize(
        "metadata,stop_reason",
        [
            ({"status": "completed"}, "end_turn"),
            ({"status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"}}, "max_tokens"),
            ({"status": "incomplete", "incomplete_details": {"reason": "content_filter"}}, "content_filtered"),
            ({"status": "incomplete", "incomplete_details": {"reason": "other"}}, "other"),
            ({"status": "incomplete"}, None),
            ({"status": "failed"}, None),
            # newer langchain-openai releases copy the status into finish_reason and add a normalized reason
            ({"status": "completed", "finish_reason": "completed"}, "end_turn"),
            (
                {
                    "status": "incomplete",
                    "finish_reason": "incomplete",
                    "incomplete_details": {"reason": "max_output_tokens"},
                },
                "max_tokens",
            ),
            (
                {"status": "completed", "finish_reason": "completed", "normalized_finish_reason": "tool_call"},
                "tool_use",
            ),
            ({"finish_reason": "length", "normalized_finish_reason": "length"}, "max_tokens"),
            ({"finish_reason": "stop", "normalized_finish_reason": "other"}, "end_turn"),
        ],
    )
    def test_responses_api_status_becomes_a_converse_stop_reason(self, metadata, stop_reason):
        assert _provider().response_info(self.REF, metadata).stop_reason == stop_reason

    def test_an_openai_provider_keeps_the_requested_id_when_openai_answers_with_a_snapshot(self):
        provider = _provider(id="oai", type="openai", base_url=None, models=())
        ref = ModelRef("oai", "gpt-4o")

        # the snapshot is in the catalog, but usage and prices are keyed by the model the administrator chose
        assert provider.get_profile(ModelRef("oai", "gpt-4o-2024-08-06")) is not None
        assert provider.response_info(ref, {"model_name": "gpt-4o-2024-08-06"}).model_id is None

    def test_the_response_model_is_used_only_when_declared(self):
        provider = _provider()
        assert provider.response_info(self.REF, {"model_name": "reasoner"}).model_id == "reasoner"
        assert provider.response_info(self.REF, {"model_name": "llama-2026-01-01"}).model_id is None
        assert provider.response_info(self.REF, {}).model_id is None

    def test_bedrock_keys_stay_the_default(self):
        from autolangchat.providers import BaseModelProvider

        info = BaseModelProvider(_config()).response_info(self.REF, {"modelId": "m", "stopReason": "end_turn"})
        assert (info.model_id, info.stop_reason) == ("m", "end_turn")

    def test_the_graph_uses_the_provider_vocabulary(self):
        from langchain_core.messages import AIMessage

        from autolangchat.graph.nodes.llm_call import _from_langchain_message

        provider = _provider()
        message = AIMessage(content="hi", response_metadata={"finish_reason": "length", "model_name": "llama"})
        metadata = _from_langchain_message(message, provider, self.REF)["metadata"]
        assert (metadata["stop_reason"], metadata["model_id"]) == ("max_tokens", "llama")


class TestInvocationErrors:
    def test_the_reason_is_redacted_and_no_bedrock_hint_is_added(self):
        from autolangchat.graph.nodes.llm_call import _wrap_model_invocation_error
        from autolangchat.providers.bedrock import INFERENCE_PROFILE_REQUIRED_PHRASE

        provider = _provider()
        exc = RuntimeError(f"401 for {KEY}: {INFERENCE_PROFILE_REQUIRED_PHRASE}")
        error = _wrap_model_invocation_error("local:llama", exc, SimpleNamespace(), provider)

        assert KEY not in str(error) and KEY not in error.reason
        assert "inference profile" not in str(error).lower()

    def test_the_registry_redacts_by_the_models_provider(self):
        registry = ProviderRegistry.from_configs([_config()])
        text = registry.redact_error("local:llama", RuntimeError(f"bad key {KEY}"))
        assert KEY not in text


class TestPerProviderDiscovery:
    LOCAL = {
        "id": "local",
        "type": "openai_compatible",
        "base_url": "http://gateway.internal/v1",
        "default": True,
        "default_model": "llama",
        "discovery": True,
        "models": [{"id": "llama"}, {"id": "mistral"}, {"id": "qwen"}],
    }

    @pytest.fixture
    def config(self, monkeypatch):
        import json

        from autolangchat.config import ChatConfig
        from autolangchat.providers import clear_provider_config_cache

        monkeypatch.setenv("AUTOCHAT_PROVIDERS", json.dumps([self.LOCAL, BEDROCK | {"default": False}]))
        clear_provider_config_cache()
        yield ChatConfig()
        clear_provider_config_cache()

    def _plugin(self, config):
        from autolangchat.plugin import AutoLangChatPlugin

        plugin = object.__new__(AutoLangChatPlugin)
        plugin.config = config
        return plugin

    @pytest.mark.asyncio
    async def test_a_non_bedrock_default_provider_is_filtered_by_its_own_ids(self, config, monkeypatch):
        from unittest.mock import AsyncMock

        bedrock = AsyncMock(return_value=None)
        monkeypatch.setattr(BedrockProvider, "discover_models", bedrock)
        monkeypatch.setattr(OpenAIProvider, "discover_models", AsyncMock(return_value={"llama", "qwen"}))

        assert config.get_available_models() == ["llama", "mistral", "qwen"]
        await self._plugin(config)._startup_discover_models()

        assert config.get_available_models() == ["llama", "qwen"]
        assert config._invocable_model_ids == {"llama", "qwen"}
        bedrock.assert_awaited_once()  # a non-default provider's catalog is filtered too

    @pytest.mark.asyncio
    async def test_a_provider_offered_only_in_the_provider_catalog_is_filtered(self, config, monkeypatch):
        invocable = {BEDROCK["default_model"]}
        monkeypatch.setattr(BedrockProvider, "discover_models", AsyncMock(return_value=invocable))
        monkeypatch.setattr(OpenAIProvider, "discover_models", AsyncMock(return_value=None))

        await self._plugin(config)._startup_discover_models()

        offered = config.get_provider_catalog_for_ui()["provider_models"]["bedrock"]
        assert [model["id"] for model in offered] == [f"bedrock:{BEDROCK['default_model']}"]

    @pytest.mark.asyncio
    async def test_a_provider_is_asked_when_another_providers_list_offers_its_models(self, monkeypatch):
        import json

        from autolangchat.config import ChatConfig
        from autolangchat.providers import clear_provider_config_cache

        local = self.LOCAL | {"available_models": ["llama", f"bedrock:{BEDROCK['default_model']}"]}
        monkeypatch.setenv("AUTOCHAT_PROVIDERS", json.dumps([local, BEDROCK | {"default": False}]))
        clear_provider_config_cache()
        config = ChatConfig()
        asked = AsyncMock(return_value=None)
        monkeypatch.setattr(BedrockProvider, "discover_models", asked)
        monkeypatch.setattr(OpenAIProvider, "discover_models", AsyncMock(return_value=None))

        await self._plugin(config)._startup_discover_models()

        asked.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_a_provider_whose_discovery_raises_does_not_abort_startup(self, config, monkeypatch, caplog):
        monkeypatch.setattr(BedrockProvider, "discover_models", AsyncMock(return_value=None))
        monkeypatch.setattr(OpenAIProvider, "discover_models", AsyncMock(side_effect=RuntimeError("boom")))

        with caplog.at_level(logging.WARNING):
            await self._plugin(config)._startup_discover_models()

        assert "discovery failed for provider 'local' (RuntimeError)" in caplog.text
        assert config.get_available_models() == ["llama", "mistral", "qwen"]

    @pytest.mark.asyncio
    async def test_a_failed_discovery_leaves_the_declared_list(self, config, monkeypatch):
        from unittest.mock import AsyncMock

        monkeypatch.setattr(BedrockProvider, "discover_models", AsyncMock())
        monkeypatch.setattr(OpenAIProvider, "discover_models", AsyncMock(return_value=None))
        await self._plugin(config)._startup_discover_models()

        assert config.get_available_models() == ["llama", "mistral", "qwen"]
        assert config._invocable_model_ids is None

    @pytest.mark.asyncio
    async def test_providers_without_the_flag_are_not_asked(self, config, monkeypatch):
        from unittest.mock import AsyncMock

        ask = AsyncMock(return_value={"llama"})
        monkeypatch.setattr(OpenAIProvider, "discover_models", ask)
        monkeypatch.setattr(config, "model_discovery_enabled", False)
        monkeypatch.setattr(BedrockProvider, "discover_models", AsyncMock())
        # discovery is on in the entry, so only the Bedrock one is skipped by the global switch
        await self._plugin(config)._startup_discover_models()
        ask.assert_awaited_once()

    def test_an_empty_intersection_is_ignored(self, config, caplog):
        config.set_invocable_model_ids({"unrelated"}, "local")
        with caplog.at_level(logging.WARNING):
            assert config.get_available_models() == ["llama", "mistral", "qwen"]
        assert "matched none" in caplog.text

    def test_none_clears_a_providers_filter(self, config):
        config.set_invocable_model_ids({"llama"}, "local")
        config.set_invocable_model_ids(None, "local")
        assert config.get_available_models() == ["llama", "mistral", "qwen"]


class TestSummarizationUsage:
    @pytest.mark.asyncio
    async def test_the_summarizer_model_is_attributed_with_its_provider(self, monkeypatch):
        import json
        from unittest.mock import AsyncMock

        from autolangchat.providers import clear_provider_config_cache

        monkeypatch.setenv(
            "AUTOCHAT_PROVIDERS", json.dumps([TestPerProviderDiscovery.LOCAL | {"default": False}, BEDROCK])
        )
        clear_provider_config_cache()

        from langchain_core.messages import AIMessage

        from autolangchat.config import ChatConfig
        from autolangchat.message_preprocessor import MessagePreprocessor
        from autolangchat.usage.ledger import UsageLedger

        ledger = UsageLedger("turn-1")
        llm = MagicMock(spec=["ainvoke", "model_name"])
        llm.ainvoke = AsyncMock(
            return_value=AIMessage(
                content="short", usage_metadata={"input_tokens": 9, "output_tokens": 2, "total_tokens": 11}
            )
        )
        processor = MessagePreprocessor(
            config=ChatConfig(), llm_client=llm, usage_ledger=ledger, llm_model_id="local:llama"
        )

        await processor._summarize_with_llm("x" * 100, 20)

        (event,) = ledger.events
        assert (event.purpose, event.provider_id, event.input_tokens) == ("summarization", "local", 9)
