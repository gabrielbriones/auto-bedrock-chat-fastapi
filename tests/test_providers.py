"""XMGPLAT-11854 -- provider layer: ModelRef, registry, credentials and the Bedrock adapter."""

from __future__ import annotations

import os
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from autolangchat.config import ChatConfig
from autolangchat.exceptions import ConfigurationError
from autolangchat.model_capabilities import (
    DEFAULT_READ_TIMEOUT,
    build_bedrock_kwargs,
    get_max_output_tokens,
    get_model_profile,
    supports_prompt_caching,
    supports_temperature,
    supports_tool_calling,
)
from autolangchat.providers import (
    BaseModelProvider,
    ChatModelParams,
    ModelCapabilities,
    ModelProvider,
    ModelRef,
    ProviderConfig,
    ProviderRegistry,
    capabilities_for,
    get_provider_registry,
    normalize_model_key,
    register_provider_type,
    resolve_credential,
)
from autolangchat.providers.base import normalize_usage
from autolangchat.providers.bedrock import BedrockProvider
from autolangchat.providers.registry import _PROVIDER_TYPES
from tests.provider_settings import provider_env

SONNET_5 = "us.anthropic.claude-sonnet-5"
LLAMA_3_3 = "meta.llama3-3-70b-instruct-v1:0"
NOVA_PRO = "amazon.nova-pro-v1:0"
INFERENCE_PROFILE_ERROR = (
    f"Invocation of model ID {LLAMA_3_3} with on-demand throughput isn\u2019t supported. "
    "Retry your request with the ID or ARN of an inference profile that contains this model."
)


def _config(**overrides) -> ChatConfig:
    return ChatConfig().model_copy(update=overrides)


class _FakeProvider(BaseModelProvider):
    """Minimal non-Bedrock adapter, as an OpenAI-compatible adapter would be written."""

    type = "fake"

    def __init__(self, config: ProviderConfig, settings: Any = None):
        super().__init__(config)
        self.built: list[tuple] = []

    def build_chat_model(self, ref: ModelRef, params: ChatModelParams, tools: list[Any] | None = None) -> Any:
        self.built.append((ref, params, tools))
        return MagicMock(name=f"llm:{ref}")

    def build_embeddings(self, ref: ModelRef) -> Any:
        return MagicMock(name=f"embeddings:{ref}")

    def list_models(self):
        return []

    def capabilities(self, ref: ModelRef) -> ModelCapabilities:
        return ModelCapabilities(tool_calling=False, max_input_tokens=8000)

    async def health(self, ref: ModelRef) -> None:
        return None


@pytest.fixture
def fake_type():
    register_provider_type("fake", _FakeProvider)
    yield
    _PROVIDER_TYPES.pop("fake", None)


class TestModelRef:
    IDS = {"bedrock", "local"}

    def _parse(self, text, default="bedrock"):
        return ModelRef.parse(text, default_provider_id=default, provider_ids=self.IDS)

    def test_bare_id_resolves_to_the_default_provider(self):
        assert self._parse(SONNET_5) == ModelRef("bedrock", SONNET_5)
        assert self._parse(SONNET_5, default="local") == ModelRef("local", SONNET_5)

    def test_prefixed_id_names_its_provider(self):
        assert self._parse(f"local:{SONNET_5}") == ModelRef("local", SONNET_5)

    def test_bedrock_ids_containing_a_colon_stay_bare(self):
        assert self._parse(NOVA_PRO) == ModelRef("bedrock", NOVA_PRO)
        assert self._parse(f"bedrock:{NOVA_PRO}") == ModelRef("bedrock", NOVA_PRO)

    def test_unregistered_prefix_is_part_of_the_model_id(self):
        assert self._parse("openai:gpt-4o") == ModelRef("bedrock", "openai:gpt-4o")

    def test_whitespace_is_stripped(self):
        assert self._parse("  local: m1 ") == ModelRef("local", "m1")

    @pytest.mark.parametrize("text", ["", "   ", None, "bedrock:", "bedrock:  "])
    def test_empty_references_are_rejected(self, text):
        with pytest.raises(ValueError):
            self._parse(text)

    def test_string_form_and_canonical_key(self):
        ref = ModelRef("bedrock", SONNET_5)
        assert str(ref) == f"bedrock:{SONNET_5}"
        assert ref.key("bedrock") == SONNET_5
        assert ref.key("local") == f"bedrock:{SONNET_5}"

    def test_parse_passes_model_refs_through(self):
        ref = ModelRef("local", "m1")
        assert self._parse(ref) is ref


class TestProviderRegistry:
    def test_default_registry_is_a_single_bedrock_entry(self):
        registry = get_provider_registry(_config())
        assert registry.ids == ["bedrock"]
        assert registry.default_id == "bedrock"
        assert isinstance(registry.default, BedrockProvider)
        assert registry.describe() == [{"id": "bedrock", "label": "Amazon Bedrock"}]

    def test_bedrock_adapter_satisfies_the_protocol(self):
        assert isinstance(get_provider_registry().default, ModelProvider)

    def test_default_is_the_flagged_entry_else_the_first(self, fake_type):
        configs = [ProviderConfig("bedrock", "bedrock"), ProviderConfig("local", "fake", default=True)]
        assert ProviderRegistry.from_configs(configs).default_id == "local"
        configs = [ProviderConfig("local", "fake"), ProviderConfig("bedrock", "bedrock")]
        assert ProviderRegistry.from_configs(configs).default_id == "local"

    def test_bare_ids_resolve_to_the_registry_default_not_bedrock(self, fake_type):
        configs = [ProviderConfig("bedrock", "bedrock"), ProviderConfig("local", "fake", default=True)]
        registry = ProviderRegistry.from_configs(configs)

        assert registry.resolve("m1") == ModelRef("local", "m1")
        assert registry.resolve(f"bedrock:{SONNET_5}") == ModelRef("bedrock", SONNET_5)
        assert registry.key("local:m1") == "m1"
        assert registry.key(SONNET_5) == SONNET_5
        assert registry.key(f"bedrock:{SONNET_5}") == f"bedrock:{SONNET_5}"

    def test_calls_are_routed_to_the_model_provider(self, fake_type):
        configs = [ProviderConfig("bedrock", "bedrock", default=True), ProviderConfig("local", "fake")]
        registry = ProviderRegistry.from_configs(configs)
        params = ChatModelParams(max_tokens=5)
        tools = [object()]

        registry.build_chat_model("local:m1", params, tools)

        assert registry.get("local").built == [(ModelRef("local", "m1"), params, tools)]
        assert registry.capabilities("local:m1").max_input_tokens == 8000
        assert registry.capabilities(SONNET_5).tool_calling is True

    @pytest.mark.parametrize(
        "configs,message",
        [
            ([], "At least one"),
            ([ProviderConfig("bedrock", "bedrock"), ProviderConfig("bedrock", "bedrock")], "Duplicate"),
            ([ProviderConfig("Bad.Id", "bedrock")], "Invalid provider id"),
            ([ProviderConfig("a", "bedrock", default=True), ProviderConfig("b", "bedrock", default=True)], "Only one"),
            ([ProviderConfig("a", "nope")], "default provider 'a' has type 'nope'"),
        ],
    )
    def test_invalid_provider_lists_fail(self, configs, message):
        with pytest.raises(ConfigurationError, match=message):
            ProviderRegistry.from_configs(configs)

    def test_unknown_provider_lookup_fails(self):
        with pytest.raises(ConfigurationError, match="Unknown provider"):
            get_provider_registry().get("openai")

    def test_capabilities_for_an_empty_model_uses_unknown_model_defaults(self):
        assert capabilities_for(None) == ModelCapabilities()
        assert capabilities_for("") == ModelCapabilities()


class TestCredentialResolver:
    def test_ambient_needs_no_secret(self):
        assert resolve_credential("ambient") is None

    def test_env_reference_reads_the_variable(self, monkeypatch):
        monkeypatch.setenv("XMG_TEST_KEY", "s3cret")
        secret = resolve_credential("env:XMG_TEST_KEY")
        assert secret.get_secret_value() == "s3cret"
        assert "s3cret" not in repr(secret)

    @pytest.mark.parametrize("ref", ["env:", "env:XMG_UNSET_KEY"])
    def test_missing_env_value_fails(self, ref, monkeypatch):
        monkeypatch.delenv("XMG_UNSET_KEY", raising=False)
        with pytest.raises(ConfigurationError):
            resolve_credential(ref)

    def test_unknown_scheme_fails_without_echoing_the_value(self):
        with pytest.raises(ConfigurationError) as exc_info:
            resolve_credential("sk-pasted-secret")
        assert "sk-pasted-secret" not in str(exc_info.value)

    def test_bedrock_accepts_only_ambient(self, monkeypatch):
        monkeypatch.setenv("XMG_TEST_KEY", "s3cret")
        with pytest.raises(ConfigurationError, match="ambient"):
            BedrockProvider(ProviderConfig("bedrock", "bedrock", credential_ref="env:XMG_TEST_KEY"))


def _without_botocore_config(kwargs):
    kwargs = dict(kwargs)
    config = kwargs.pop("config", None)
    if config is not None:
        kwargs["config"] = (config.read_timeout, config.retries)
    return kwargs


class TestBedrockParity:
    """Request kwargs must be identical to what each site passed to ``build_bedrock_kwargs`` before."""

    CONFIGS = [
        {},
        {"temperature": 0.3, "top_p": 0.5, "max_tokens": 100_000},
        {"max_tokens": 64, "timeout": 900},
    ]

    @pytest.mark.parametrize("overrides", CONFIGS)
    @pytest.mark.parametrize("model_id", [SONNET_5, LLAMA_3_3, NOVA_PRO, "nope.not-a-model"])
    def test_chat_graph_kwargs(self, overrides, model_id):
        config = _config(**overrides)
        legacy = build_bedrock_kwargs(model_id, config, read_timeout=config.timeout or DEFAULT_READ_TIMEOUT)

        with patch("langchain_aws.ChatBedrockConverse") as mock_cls:
            from autolangchat.graph.nodes.llm_call import _build_llm

            _build_llm(model_id, config)

        assert _without_botocore_config(mock_cls.call_args.kwargs) == _without_botocore_config(legacy)

    def test_every_catalog_model_matches_the_legacy_builder(self):
        config = _config(max_tokens=999_999, temperature=0.2)
        provider = get_provider_registry(config).default
        for model_id in config.get_available_models():
            ref = ModelRef("bedrock", model_id)
            assert provider.chat_model_kwargs(ref, ChatModelParams.from_config(config)) == build_bedrock_kwargs(
                model_id, config
            )

    @pytest.mark.parametrize("overrides", CONFIGS)
    def test_title_health_and_synthesizer_kwargs(self, overrides):
        config = _config(**overrides)
        provider = get_provider_registry(config).default
        ref = ModelRef("bedrock", LLAMA_3_3)

        title = provider.chat_model_kwargs(ref, ChatModelParams(max_tokens=60))
        health = provider.chat_model_kwargs(ref, ChatModelParams(max_tokens=10))
        synth = provider.chat_model_kwargs(ref, ChatModelParams(max_tokens=config.max_tokens, temperature=0.0))

        assert title == build_bedrock_kwargs(LLAMA_3_3, config, max_tokens=60, temperature=None, top_p=None)
        assert health == build_bedrock_kwargs(LLAMA_3_3, config, max_tokens=10, temperature=None, top_p=None)
        assert synth == build_bedrock_kwargs(
            LLAMA_3_3,
            config,
            max_tokens=config.max_tokens,
            temperature=0.0,
            top_p=None,
            region_name="us-east-1",
        )

    def test_synthesizer_without_config_uses_legacy_defaults(self):
        provider = get_provider_registry(None).default
        kwargs = provider.chat_model_kwargs(
            ModelRef("bedrock", LLAMA_3_3), ChatModelParams(max_tokens=4096, temperature=0.0)
        )
        assert kwargs == build_bedrock_kwargs(
            LLAMA_3_3, None, max_tokens=4096, temperature=0.0, top_p=None, region_name="us-east-1"
        )


class TestBedrockProvider:
    def _provider(self, **overrides):
        return get_provider_registry(_config(**overrides)).default

    @pytest.mark.parametrize("model_id", [SONNET_5, LLAMA_3_3, NOVA_PRO, "nope.not-a-model"])
    def test_capabilities_mirror_the_profile_helpers(self, model_id):
        caps = self._provider().capabilities(ModelRef("bedrock", model_id))
        assert caps.tool_calling is supports_tool_calling(model_id)
        assert caps.temperature is supports_temperature(model_id)
        assert caps.max_output_tokens == get_max_output_tokens(model_id)
        assert caps.max_input_tokens == get_model_profile(model_id).get("max_input_tokens")
        assert caps.prompt_caching is supports_prompt_caching(model_id)

    def test_list_models_covers_the_profile_catalog(self):
        profiles = {profile.ref.model_id: profile for profile in self._provider().list_models()}
        assert profiles[SONNET_5].name == get_model_profile(SONNET_5)["name"]
        assert profiles[SONNET_5].ref == ModelRef("bedrock", SONNET_5)

    def test_inference_profile_error_maps_to_a_region_prefixed_retry(self):
        provider = BedrockProvider(ProviderConfig("bedrock", "bedrock", region="eu-west-1", default_region="global"))
        retry = provider.retry_ref_for_error(ModelRef("bedrock", LLAMA_3_3), Exception(INFERENCE_PROFILE_ERROR))
        assert retry == ModelRef("bedrock", f"eu.{LLAMA_3_3}")

    def test_unrelated_errors_have_no_retry(self):
        assert self._provider().retry_ref_for_error(ModelRef("bedrock", LLAMA_3_3), Exception("boom")) is None

    def test_context_overflow_classification(self):
        provider = self._provider()
        assert provider.is_context_overflow(Exception("Input is too long for requested model"))
        assert not provider.is_context_overflow(Exception("AccessDeniedException"))

    def test_usage_normalization_includes_cache_tokens(self):
        usage = {
            "input_tokens": 100,
            "output_tokens": 5,
            "input_token_details": {"cache_read": 60, "cache_creation": 10},
        }
        assert self._provider().normalize_usage(usage) == {
            "input_tokens": 100,
            "output_tokens": 5,
            "cache_read_tokens": 60,
            "cache_write_tokens": 10,
        }
        assert normalize_usage(None) == {}

    async def test_health_probes_with_a_tiny_request(self):
        llm = MagicMock()
        llm.ainvoke = AsyncMock()
        with patch("langchain_aws.ChatBedrockConverse", return_value=llm) as mock_cls:
            await get_provider_registry(_config(temperature=0.5)).health(LLAMA_3_3)

        assert mock_cls.call_args.kwargs["max_tokens"] == 10
        assert "temperature" not in mock_cls.call_args.kwargs
        llm.ainvoke.assert_awaited_once()

    async def test_embeddings_client_binds_resolved_model_and_strips_provider_prefix(self):
        config = _config()
        raw_client = MagicMock()
        raw_client.generate_embedding = AsyncMock(return_value=[0.1, 0.2])
        raw_client.generate_embeddings_batch = AsyncMock(return_value=[[0.1, 0.2]])

        with patch("autolangchat.rag.bedrock_embeddings.BedrockEmbeddingClient", return_value=raw_client) as mock_cls:
            client = get_provider_registry(config).build_embeddings("cohere.embed-english-v3")

        mock_cls.assert_called_once_with(config, "us-east-1")
        assert client.model_id == "cohere.embed-english-v3"

        await client.generate_embedding("hello")
        raw_client.generate_embedding.assert_awaited_with("hello", "cohere.embed-english-v3")

        await client.generate_embeddings_batch(["a", "b"])
        raw_client.generate_embeddings_batch.assert_awaited_with(["a", "b"], "cohere.embed-english-v3", batch_size=25)

        await client.generate_embedding("hello", model_id="bedrock:amazon.titan-embed-text-v2:0")
        raw_client.generate_embedding.assert_awaited_with("hello", "amazon.titan-embed-text-v2:0")

        await client.generate_embeddings_batch(["a"], model_id="bedrock:amazon.titan-embed-text-v2:0", batch_size=10)
        raw_client.generate_embeddings_batch.assert_awaited_with(["a"], "amazon.titan-embed-text-v2:0", batch_size=10)

        await client.generate_embedding("hello", model_id="amazon.titan-embed-text-v2:0")
        raw_client.generate_embedding.assert_awaited_with("hello", "amazon.titan-embed-text-v2:0")

        with pytest.raises(ConfigurationError, match="other"):
            await client.generate_embedding("hello", model_id=ModelRef("other", "m1"))

    async def test_discovery_delegates_to_bedrock_control_plane(self):
        config = _config()
        with patch(
            "autolangchat.model_capabilities.discover_invocable_model_ids", AsyncMock(return_value={SONNET_5})
        ) as discover:
            assert await get_provider_registry(config).default.discover_models() == {SONNET_5}
        discover.assert_awaited_once_with("us-east-1")

    def test_tools_are_bound_only_when_supported(self):
        llm = MagicMock()
        with patch("langchain_aws.ChatBedrockConverse", return_value=llm):
            provider = self._provider()
            provider.build_chat_model(ModelRef("bedrock", SONNET_5), ChatModelParams(), tools=[SimpleNamespace()])
            llm.bind_tools.assert_called_once()
            llm.bind_tools.reset_mock()
            with patch("autolangchat.providers.bedrock.supports_tool_calling", return_value=False):
                provider.build_chat_model(ModelRef("bedrock", "v.m"), ChatModelParams(), tools=[SimpleNamespace()])
            llm.bind_tools.assert_not_called()


def _chat_config(**env) -> ChatConfig:
    with patch.dict(os.environ, env, clear=True):
        return ChatConfig()


class TestConfigNormalization:
    def test_normalize_model_key(self):
        assert normalize_model_key(SONNET_5) == SONNET_5
        assert normalize_model_key(f"bedrock:{NOVA_PRO}") == NOVA_PRO
        assert normalize_model_key(NOVA_PRO) == NOVA_PRO

    def test_prefixed_model_ids_are_accepted_and_normalized(self):
        config = _chat_config(
            **provider_env(
                f"bedrock:{SONNET_5}",
                fallback_model=f"bedrock:{LLAMA_3_3}",
                available_models=[f"bedrock:{NOVA_PRO}", LLAMA_3_3],
            ),
            KB_EMBEDDING_MODEL="bedrock:amazon.titan-embed-text-v2:0",
        )
        assert config.model_id == SONNET_5
        assert config.fallback_model == LLAMA_3_3
        assert config.available_models == [NOVA_PRO, LLAMA_3_3]
        assert config.kb_embedding_model == "amazon.titan-embed-text-v2:0"

    def test_bare_ids_keep_working(self):
        assert _chat_config(**provider_env(SONNET_5)).model_id == SONNET_5

    @pytest.mark.parametrize("value", ["openai:gpt-4o", "bedrock:"])
    def test_unknown_or_empty_references_are_rejected(self, value):
        with pytest.raises((ValueError, ConfigurationError)):
            _chat_config(**provider_env(value))

    def test_dynamic_override_accepts_a_prefixed_model_id(self):
        config = _config(enable_dynamic_overrides=True, default_region="us")
        valid, rejected = config.validate_overrides({"model_id": f"bedrock:{LLAMA_3_3}", "max_tokens": 4000})
        assert rejected == []
        assert valid["model_id"] == f"us.{LLAMA_3_3}"
