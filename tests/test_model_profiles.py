"""XMGPLAT-12420 -- provider-neutral ModelProfile and per-provider model catalogs."""

from __future__ import annotations

import json
import logging
from typing import Any

import pytest

from autolangchat import context_budget as cb
from autolangchat.config import ChatConfig, validate_config
from autolangchat.context_budget import ContextBudget, estimation_params, family_for_model
from autolangchat.defaults import DEFAULT_MAX_INPUT_TOKENS_UNKNOWN, SINGLE_MSG_LENGTH_THRESHOLD_FRACTION
from autolangchat.exceptions import ConfigurationError
from autolangchat.model_capabilities import (
    get_max_output_tokens,
    get_model_profile,
    supports_prompt_caching,
    supports_temperature,
    supports_tool_calling,
)
from autolangchat.providers import (
    BaseModelProvider,
    ModelCapabilities,
    ModelPricing,
    ModelProfile,
    ModelRef,
    ProviderConfig,
    clear_provider_config_cache,
    find_profile_for,
    get_provider_registry,
    model_is_cataloged,
    parse_provider_configs,
    profile_for,
    register_provider_type,
)
from autolangchat.providers.bedrock import BedrockProvider
from autolangchat.providers.registry import _PROVIDER_TYPES

SONNET = "us.anthropic.claude-sonnet-5"
BARE_SONNET = "anthropic.claude-sonnet-5"
QWEN = "qwen3-coder"
BEDROCK = {"id": "bedrock", "type": "bedrock", "label": "Bedrock", "region": "us-east-1", "default_model": SONNET}
LOCAL = {
    "id": "local",
    "type": "openai_compatible",
    "label": "Local",
    "base_url": "http://localhost:8000/v1",
    "credential_ref": "env:XMG_LOCAL_KEY",
    "default_model": QWEN,
}


class _CatalogProvider(BaseModelProvider):
    """A non-Bedrock provider with an inline catalog, including a model id Bedrock also serves."""

    type = "openai_compatible"

    def __init__(self, config: ProviderConfig, settings: Any = None):
        super().__init__(config)

    def list_models(self) -> list[ModelProfile]:
        return [
            ModelProfile(
                ModelRef(self.id, QWEN),
                name="Qwen3 Coder",
                family="Acme",
                max_input_tokens=32_768,
                max_output_tokens=4_096,
                supports_temperature=False,
                chars_per_token=3.0,
            ),
            ModelProfile(
                ModelRef(self.id, BARE_SONNET),
                name="Sonnet via gateway",
                family="anthropic",
                max_input_tokens=50_000,
                max_output_tokens=2_000,
            ),
        ]

    def build_chat_model(self, ref, params, tools=None):
        raise NotImplementedError

    async def health(self, ref):
        return None


class _NoCatalogProvider(_CatalogProvider):
    def list_models(self) -> list[ModelProfile]:
        return []


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    for name in ("AUTOCHAT_PROVIDERS", "AUTOCHAT_PROVIDERS_FILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("XMG_LOCAL_KEY", "s3cret")
    # validate_config requires resolvable ambient AWS credentials for the Bedrock provider; CI has none
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test")
    monkeypatch.chdir(tmp_path)  # keeps the repo's .env.test out of the way
    original = dict(_PROVIDER_TYPES)
    clear_provider_config_cache()
    cb._warned_unknown_models.clear()
    yield
    _PROVIDER_TYPES.clear()
    _PROVIDER_TYPES.update(original)
    clear_provider_config_cache()
    cb._warned_unknown_models.clear()


@pytest.fixture
def catalog_type():
    register_provider_type("openai_compatible", _CatalogProvider)


@pytest.fixture
def no_catalog_type():
    register_provider_type("openai_compatible", _NoCatalogProvider)


def _providers(monkeypatch, *entries):
    monkeypatch.setenv("AUTOCHAT_PROVIDERS", json.dumps(list(entries)))
    clear_provider_config_cache()


class TestModelProfile:
    def test_defaults(self):
        profile = ModelProfile(ModelRef("local", "m1"))
        assert profile.name == "m1"
        assert profile.family == ""
        assert (profile.max_input_tokens, profile.max_output_tokens) == (None, None)
        assert profile.supports_temperature and profile.supports_top_p and profile.tool_calling
        assert not profile.reasoning and not profile.prompt_caching and not profile.is_default
        assert profile.chars_per_token is None and profile.pricing is None

    def test_family_is_normalized_to_the_raw_lowercase_key(self):
        assert ModelProfile(ModelRef("local", "m1"), family="Anthropic").family == "anthropic"

    def test_capabilities_view(self):
        profile = ModelProfile(
            ModelRef("local", "m1"),
            max_input_tokens=1000,
            max_output_tokens=100,
            supports_temperature=False,
            tool_calling=False,
            prompt_caching=True,
        )
        assert profile.capabilities == ModelCapabilities(
            tool_calling=False, temperature=False, max_input_tokens=1000, max_output_tokens=100, prompt_caching=True
        )

    @pytest.mark.parametrize("field", ["max_input_tokens", "max_output_tokens"])
    @pytest.mark.parametrize("value", [0, -1, True, 1.5, "100"])
    def test_token_limits_must_be_positive_integers(self, field, value):
        with pytest.raises(ValueError, match=field):
            ModelProfile(ModelRef("local", "m1"), **{field: value})

    @pytest.mark.parametrize("value", [0, -2.0, True, "3"])
    def test_chars_per_token_must_be_positive(self, value):
        with pytest.raises(ValueError, match="chars_per_token"):
            ModelProfile(ModelRef("local", "m1"), chars_per_token=value)

    def test_pricing_must_not_be_negative(self):
        assert ModelPricing(1.5, 6).currency == "USD"
        with pytest.raises(ValueError, match="input_per_million"):
            ModelPricing(-1, 2)
        with pytest.raises(ValueError, match="cache_read_per_million"):
            ModelPricing(1, 2, cache_read_per_million=-0.1)
        assert ModelPricing(1, 2).cache_write_per_million is None

    def test_default_profile_of_a_provider_without_a_catalog(self, no_catalog_type):
        provider = _NoCatalogProvider(ProviderConfig("local", "openai_compatible"))
        profile = provider.default_profile(ModelRef("local", "anything"))
        assert profile.is_default
        assert profile.max_input_tokens == DEFAULT_MAX_INPUT_TOKENS_UNKNOWN
        assert profile.max_output_tokens is None
        assert profile.tool_calling and profile.supports_temperature and not profile.prompt_caching


class TestBedrockCatalog:
    def _provider(self) -> BedrockProvider:
        return BedrockProvider(ProviderConfig("bedrock", "bedrock", region="us-east-1"))

    def test_profile_mirrors_the_bedrock_helpers(self):
        profile = self._provider().get_profile(ModelRef("bedrock", SONNET))
        assert profile.name == get_model_profile(SONNET)["name"]
        assert profile.family == "anthropic"
        assert profile.max_input_tokens == get_model_profile(SONNET)["max_input_tokens"]
        assert profile.max_output_tokens == get_max_output_tokens(SONNET)
        assert profile.supports_temperature is supports_temperature(SONNET)
        assert profile.supports_top_p is supports_temperature(SONNET)
        assert profile.tool_calling is supports_tool_calling(SONNET)
        assert profile.prompt_caching is supports_prompt_caching(SONNET)
        assert profile.reasoning is True
        assert not profile.is_default

    def test_unknown_model_has_no_profile_and_a_conservative_default(self):
        provider = self._provider()
        ref = ModelRef("bedrock", "acme.mystery-v1")
        assert provider.get_profile(ref) is None
        default = provider.default_profile(ref)
        assert default.is_default and default.family == "acme"
        assert default.max_input_tokens == DEFAULT_MAX_INPUT_TOKENS_UNKNOWN

    def test_catalog_acceptance_is_exact(self):
        provider = self._provider()
        assert provider.accepts_model(ModelRef("bedrock", SONNET))
        assert not provider.accepts_model(ModelRef("bedrock", "not-a-real-model"))


class TestCrossProviderLookups:
    def test_same_model_id_on_two_providers_is_two_profiles(self, monkeypatch, catalog_type):
        _providers(monkeypatch, BEDROCK | {"default": True}, LOCAL)
        registry = get_provider_registry()

        bedrock = registry.profile(BARE_SONNET)
        gateway = registry.profile(f"local:{BARE_SONNET}")

        assert bedrock.ref == ModelRef("bedrock", BARE_SONNET) and gateway.ref == ModelRef("local", BARE_SONNET)
        assert gateway.max_input_tokens == 50_000 and gateway.max_output_tokens == 2_000
        assert bedrock.max_input_tokens == get_model_profile(BARE_SONNET)["max_input_tokens"]
        assert {p.ref for p in registry.list_models() if p.ref.model_id == BARE_SONNET} == {
            ModelRef("bedrock", BARE_SONNET),
            ModelRef("local", BARE_SONNET),
        }

    def test_catalog_membership_is_checked_against_the_models_own_provider(self, monkeypatch, catalog_type):
        _providers(monkeypatch, BEDROCK | {"default": True}, LOCAL)
        assert model_is_cataloged(f"local:{QWEN}")
        assert not model_is_cataloged(QWEN)  # bare: a Bedrock id, and Bedrock has no such model
        assert not model_is_cataloged("local:not-served")
        assert find_profile_for("local:not-served") is None
        assert profile_for("local:not-served").is_default

    def test_a_provider_without_a_catalog_accepts_any_model_with_defaults(self, monkeypatch, no_catalog_type):
        _providers(monkeypatch, BEDROCK | {"default": True}, LOCAL | {"default_model": "whatever"})
        assert model_is_cataloged("local:whatever")
        profile = profile_for("local:whatever")
        assert profile.is_default and profile.max_input_tokens == DEFAULT_MAX_INPUT_TOKENS_UNKNOWN

    def test_unprofiled_models_are_warned_about_at_startup(self, monkeypatch, no_catalog_type, caplog):
        _providers(monkeypatch, BEDROCK | {"default": True}, LOCAL | {"default_model": "whatever"})
        with caplog.at_level(logging.WARNING, logger="autolangchat.providers.registry"):
            validate_config(ChatConfig())
        messages = [r.getMessage() for r in caplog.records if "has no profile" in r.getMessage()]
        assert len(messages) == 1
        assert "'whatever'" in messages[0] and "'local'" in messages[0]
        assert f"max_input_tokens={DEFAULT_MAX_INPUT_TOKENS_UNKNOWN}" in messages[0]

    def test_profiled_models_are_not_warned_about(self, monkeypatch, catalog_type):
        _providers(monkeypatch, BEDROCK | {"default": True, "available_models": [SONNET, f"local:{QWEN}"]}, LOCAL)
        assert get_provider_registry().warn_unprofiled_models(parse_provider_configs([BEDROCK, LOCAL])) == []


class TestProviderListValidation:
    def test_models_are_checked_against_the_non_bedrock_catalog(self, catalog_type):
        with pytest.raises(ConfigurationError, match="default_model 'nope' is not a recognized model of provider"):
            parse_provider_configs([BEDROCK | {"default": True}, LOCAL | {"default_model": "nope"}])
        with pytest.raises(ConfigurationError, match="available_models.*local:nope"):
            parse_provider_configs([BEDROCK | {"default": True, "available_models": ["local:nope"]}, LOCAL])

    def test_fallback_model_must_belong_to_the_same_provider(self, catalog_type):
        with pytest.raises(ConfigurationError, match="fallback_model 'local:qwen3-coder' belongs to provider 'local'"):
            parse_provider_configs([BEDROCK | {"default": True, "fallback_model": f"local:{QWEN}"}, LOCAL])
        configs = parse_provider_configs([BEDROCK | {"default": True}, LOCAL | {"fallback_model": BARE_SONNET}])
        assert configs[1].fallback_model == BARE_SONNET


class TestChatConfigWithANonBedrockDefault:
    def _config(self, monkeypatch, **local):
        _providers(monkeypatch, LOCAL | {"default": True} | local, BEDROCK)
        return ChatConfig()

    def test_model_validates_and_limits_come_from_its_profile(self, monkeypatch, catalog_type):
        config = self._config(monkeypatch)
        assert config.model_id == QWEN
        assert config.get_model_display_name() == "Qwen3 Coder"
        assert config.single_msg_length_threshold == round(SINGLE_MSG_LENGTH_THRESHOLD_FRACTION * 32_768)

    def test_models_appear_in_the_settings_catalog_with_their_profile(self, monkeypatch, catalog_type):
        config = self._config(monkeypatch, available_models=[QWEN, f"bedrock:{SONNET}"])
        entries = {entry["id"]: entry for entry in config.get_available_models_for_ui()}
        assert entries[QWEN] == {
            "id": QWEN,
            "name": "Qwen3 Coder",
            "model_family": "Acme",
            "supports_temperature": False,
            "max_input_tokens": 32_768,
            "max_output_tokens": 4_096,
        }
        assert entries[f"bedrock:{SONNET}"]["name"] == get_model_profile(SONNET)["name"]
        assert entries[f"bedrock:{SONNET}"]["model_family"] == "Anthropic"

    def test_default_catalog_is_the_default_providers(self, monkeypatch, catalog_type):
        assert self._config(monkeypatch).get_available_models() == [BARE_SONNET, QWEN]

    def test_bedrock_region_resolution_is_skipped_for_other_providers(self, monkeypatch, catalog_type):
        assert self._config(monkeypatch, default_model=BARE_SONNET).model_id == BARE_SONNET

    def test_model_family_allowlist_knows_the_non_bedrock_families(self, monkeypatch, catalog_type):
        _providers(monkeypatch, LOCAL | {"default": True}, BEDROCK)
        monkeypatch.setenv("AUTOCHAT_MODEL_FAMILY", '["acme"]')
        config = ChatConfig()
        assert config.model_family == ["Acme"]
        assert config.get_available_models() == [QWEN]

    def test_without_a_profile_the_documented_defaults_apply(self, monkeypatch, no_catalog_type):
        config = self._config(monkeypatch, default_model="whatever")
        assert config.single_msg_length_threshold == round(
            SINGLE_MSG_LENGTH_THRESHOLD_FRACTION * DEFAULT_MAX_INPUT_TOKENS_UNKNOWN
        )
        assert config.get_model_display_name() == "whatever"


class TestChatConfigWithABedrockDefault:
    def test_other_providers_models_validate_and_survive_discovery(self, monkeypatch, catalog_type):
        _providers(monkeypatch, BEDROCK | {"default": True, "available_models": [SONNET, f"local:{QWEN}"]}, LOCAL)
        config = ChatConfig()
        config.set_invocable_model_ids({SONNET})
        assert config.get_available_models() == [SONNET, f"local:{QWEN}"]

    def test_override_max_tokens_is_checked_against_the_non_bedrock_cap(self, monkeypatch, catalog_type):
        _providers(monkeypatch, BEDROCK | {"default": True}, LOCAL)
        monkeypatch.setenv("AUTOCHAT_ENABLE_DYNAMIC_OVERRIDES", "true")
        valid, reasons = ChatConfig().validate_overrides({"model_id": f"local:{QWEN}", "max_tokens": 5_000})
        assert valid == {"model_id": f"local:{QWEN}"}
        assert any("max_output_tokens (4096)" in reason for reason in reasons)

    def test_override_to_a_model_outside_the_catalog_is_rejected(self, monkeypatch, catalog_type):
        _providers(monkeypatch, BEDROCK | {"default": True}, LOCAL)
        monkeypatch.setenv("AUTOCHAT_ENABLE_DYNAMIC_OVERRIDES", "true")
        valid, reasons = ChatConfig().validate_overrides({"model_id": "local:not-served"})
        assert valid == {}
        assert reasons == ["model_id 'local:not-served' is not a recognized model of provider 'local'"]


class TestContextBudgetWithANonBedrockProfile:
    def test_limits_family_and_ratio_come_from_the_profile(self, monkeypatch, catalog_type):
        _providers(monkeypatch, BEDROCK | {"default": True}, LOCAL)
        budget = ContextBudget.for_model(f"local:{QWEN}", max_tokens=10_000)
        assert budget.max_input_tokens == 32_768 and budget.max_input_tokens_known
        assert budget.reserved_output_tokens == 4_096
        assert budget.model_family == "acme"
        assert budget.chars_per_token_override == 3.0
        assert budget.estimate("x" * 300) == 100
        assert budget.chars_per_token("json") == 3.0

    def test_the_same_model_id_gets_each_providers_limits(self, monkeypatch, catalog_type):
        _providers(monkeypatch, BEDROCK | {"default": True}, LOCAL)
        bedrock = ContextBudget.for_model(BARE_SONNET, max_tokens=100)
        gateway = ContextBudget.for_model(f"local:{BARE_SONNET}", max_tokens=100)
        assert gateway.max_input_tokens == 50_000
        assert bedrock.max_input_tokens == get_model_profile(BARE_SONNET)["max_input_tokens"]
        assert bedrock.chars_per_token_override is None

    def test_a_model_without_a_profile_uses_the_default_and_warns_once(self, monkeypatch, no_catalog_type, caplog):
        _providers(monkeypatch, BEDROCK | {"default": True}, LOCAL | {"default_model": "whatever"})
        with caplog.at_level(logging.WARNING, logger="autolangchat.context_budget"):
            first = ContextBudget.for_model("local:whatever")
            ContextBudget.for_model("local:whatever")
        assert first.max_input_tokens == DEFAULT_MAX_INPUT_TOKENS_UNKNOWN and not first.max_input_tokens_known
        assert first.model_family == ""
        assert len([r for r in caplog.records if "local:whatever" in r.getMessage()]) == 1

    def test_spill_and_family_lookups_use_the_profile(self, monkeypatch, catalog_type):
        _providers(monkeypatch, BEDROCK | {"default": True}, LOCAL)
        assert estimation_params(f"local:{QWEN}") == ("acme", 3.0)
        assert family_for_model(f"local:{QWEN}") == "acme"
        assert estimation_params(SONNET) == ("anthropic", None)
