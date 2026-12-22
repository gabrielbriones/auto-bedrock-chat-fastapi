"""XMGPLAT-12423 -- provider list loading, validation, credential resolution and redaction."""

from __future__ import annotations

import dataclasses
import json
import logging
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from autolangchat.config import ChatConfig, load_config, validate_config
from autolangchat.exceptions import ConfigurationError
from autolangchat.model_capabilities import build_bedrock_kwargs, get_max_output_tokens
from autolangchat.providers import (
    BaseModelProvider,
    ChatModelParams,
    ModelRef,
    active_provider_configs,
    clear_provider_config_cache,
    get_provider_registry,
    load_provider_configs,
    normalize_model_key,
    parse_provider_configs,
    register_provider_type,
)
from autolangchat.providers.registry import _PROVIDER_TYPES

SONNET = "us.anthropic.claude-sonnet-5"
OPUS = "us.anthropic.claude-opus-4-8"
BEDROCK = {"id": "bedrock", "type": "bedrock", "label": "Bedrock", "region": "us-east-1", "default_model": SONNET}
REAL_BEDROCK = BEDROCK | {"default_model": "us.anthropic.claude-sonnet-5"}
COMPAT = {
    "id": "local",
    "type": "openai_compatible",
    "label": "Local",
    "base_url": "http://localhost:8000/v1",
    "credential_ref": "env:XMG_LOCAL_KEY",
    "default_model": "llama",
}


@pytest.fixture(autouse=True)
def _isolated_provider_settings(monkeypatch, tmp_path):
    for name in ("AUTOCHAT_PROVIDERS", "AUTOCHAT_PROVIDERS_FILE", "XMG_LOCAL_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)  # keeps the repo's .env.test (which configures a provider) out of the way
    clear_provider_config_cache()
    yield
    clear_provider_config_cache()


def _parse(*entries):
    return parse_provider_configs(list(entries))


class TestParsing:
    def test_bedrock_and_openai_compatible_entries_load(self, monkeypatch):
        monkeypatch.setenv("XMG_LOCAL_KEY", "s3cret")
        configs = _parse(
            {**BEDROCK, "default_region": "EU", "available_models": [SONNET, OPUS], "fallback_model": OPUS}, COMPAT
        )

        bedrock, local = configs
        assert (bedrock.id, bedrock.type, bedrock.region, bedrock.default_region) == (
            "bedrock",
            "bedrock",
            "us-east-1",
            "eu",
        )
        assert bedrock.available_models == (SONNET, OPUS)
        assert bedrock.fallback_model == OPUS
        assert bedrock.credential is None
        assert (local.base_url, local.verify_ssl, local.credential.get_secret_value()) == (
            "http://localhost:8000/v1",
            True,
            "s3cret",
        )

    def test_providers_key_wrapper_is_accepted(self):
        assert [c.id for c in parse_provider_configs({"providers": [BEDROCK]})] == ["bedrock"]

    @pytest.mark.parametrize(
        "entry,message",
        [
            ({**BEDROCK, "type": "azure"}, "unknown or missing type"),
            ({k: v for k, v in BEDROCK.items() if k != "type"}, "unknown or missing type"),
            ({**BEDROCK, "id": "Bad.Id"}, "id: .*must match"),
            ({k: v for k, v in BEDROCK.items() if k != "region"}, "region: Field required"),
            ({k: v for k, v in BEDROCK.items() if k != "default_model"}, "default_model: Field required"),
            ({**BEDROCK, "default_region": "mars"}, "default_region"),
            ({**BEDROCK, "base_url": "http://x"}, "base_url: Extra inputs are not permitted"),
            ({k: v for k, v in COMPAT.items() if k != "base_url"}, "base_url: Field required"),
            ({**COMPAT, "base_url": "ftp://x"}, "base_url: .*http"),
            ({**COMPAT, "timeout": 0}, "timeout"),
            ("not-an-object", "must be an object"),
        ],
    )
    def test_schema_errors_fail(self, entry, message, monkeypatch):
        monkeypatch.setenv("XMG_LOCAL_KEY", "s3cret")
        with pytest.raises(ConfigurationError, match=message):
            _parse(entry)

    @pytest.mark.parametrize("data", [[], {}, None, "bedrock", {"providers": []}])
    def test_an_empty_or_malformed_list_fails(self, data):
        with pytest.raises(ConfigurationError, match="non-empty list"):
            parse_provider_configs(data)

    def test_duplicate_ids_and_two_defaults_fail(self):
        with pytest.raises(ConfigurationError, match="Duplicate"):
            _parse(BEDROCK, BEDROCK)
        with pytest.raises(ConfigurationError, match="Only one"):
            _parse({**BEDROCK, "default": True}, {**BEDROCK, "id": "other", "default": True})

    def test_default_flags_are_preserved(self, monkeypatch):
        monkeypatch.setenv("XMG_LOCAL_KEY", "s3cret")
        first, flagged = _parse(BEDROCK, {**COMPAT, "default": True})
        assert (first.default, flagged.default) == (False, True)


class TestDeclaredModels:
    CATALOG = {
        **COMPAT,
        "models": [
            {
                "id": "llama",
                "name": "Llama 3.3",
                "family": "Meta",
                "max_input_tokens": 131072,
                "max_output_tokens": 4096,
                "supports_top_p": False,
                "reasoning": True,
                "chars_per_token": 3.5,
            },
            {"id": "mistral"},
        ],
    }

    def test_models_become_profiles_of_the_provider(self, monkeypatch):
        monkeypatch.setenv("XMG_LOCAL_KEY", "s3cret")
        (config,) = _parse(self.CATALOG)

        llama, mistral = config.models
        assert llama.ref == ModelRef("local", "llama")
        assert (llama.name, llama.family, llama.max_input_tokens, llama.max_output_tokens) == (
            "Llama 3.3",
            "meta",
            131072,
            4096,
        )
        assert (llama.supports_top_p, llama.reasoning, llama.chars_per_token) == (False, True, 3.5)
        assert llama.pricing is None
        assert (mistral.name, mistral.max_input_tokens, mistral.supports_temperature) == ("mistral", None, True)

    def test_available_models_default_to_the_declared_ids(self, monkeypatch):
        monkeypatch.setenv("XMG_LOCAL_KEY", "s3cret")
        (config,) = _parse(self.CATALOG)
        assert config.available_models == ("llama", "mistral")
        (narrowed,) = _parse({**self.CATALOG, "available_models": ["mistral"]})
        assert narrowed.available_models == ("mistral",)

    @pytest.mark.parametrize(
        "field,value",
        [
            ("default_model", "undeclared"),
            ("fallback_model", "undeclared"),
            ("available_models", ["llama", "undeclared"]),
        ],
    )
    def test_models_outside_a_declared_catalog_fail(self, field, value, monkeypatch):
        monkeypatch.setenv("XMG_LOCAL_KEY", "s3cret")
        with pytest.raises(ConfigurationError, match=field):
            _parse({**self.CATALOG, field: value})

    def test_without_models_any_id_is_accepted(self, monkeypatch):
        monkeypatch.setenv("XMG_LOCAL_KEY", "s3cret")
        (config,) = _parse({**COMPAT, "default_model": "anything", "fallback_model": "other"})
        assert config.models == () and config.available_models == ()

    @pytest.mark.parametrize(
        "model,message",
        [
            ({"id": "m", "prompt_caching": True}, "models.0.prompt_caching: .*only supported for Bedrock"),
            ({"id": "m", "max_input_tokens": 0}, "max_input_tokens"),
            ({"id": "m", "max_input_tokens": True}, "max_input_tokens"),
            ({"id": "m", "chars_per_token": -1}, "chars_per_token"),
            ({"id": "m", "pricing": {"input_per_million": -1, "output_per_million": 1}}, "input_per_million"),
            ({"id": "m", "pricing": {"input_per_million": 1}}, "output_per_million: Field required"),
            ({"id": "m", "context_window": 8}, "context_window: Extra inputs are not permitted"),
            ({"id": " "}, "must not be blank"),
        ],
    )
    def test_invalid_model_entries_fail(self, model, message, monkeypatch):
        monkeypatch.setenv("XMG_LOCAL_KEY", "s3cret")
        with pytest.raises(ConfigurationError, match=message):
            _parse({**COMPAT, "default_model": "m", "models": [model]})

    def test_duplicate_model_ids_fail(self, monkeypatch):
        monkeypatch.setenv("XMG_LOCAL_KEY", "s3cret")
        with pytest.raises(ConfigurationError, match="model ids must be unique"):
            _parse({**COMPAT, "default_model": "m", "models": [{"id": "m"}, {"id": "m"}]})

    def test_bedrock_entries_cannot_declare_models(self):
        with pytest.raises(ConfigurationError, match="models: Extra inputs are not permitted"):
            _parse({**BEDROCK, "models": [{"id": "m"}]})

    def test_openai_compatible_entries_cannot_price_models(self, monkeypatch):
        monkeypatch.setenv("XMG_LOCAL_KEY", "s3cret")
        priced = {"id": "llama", "pricing": {"input_per_million": 0.5, "output_per_million": 1.5}}
        with pytest.raises(ConfigurationError, match=r"models\.0\.pricing: not supported.*always report no cost"):
            _parse({**COMPAT, "models": [priced]})


class TestOpenAICatalog:
    """``openai`` entries have langchain-openai's catalog, which their ``models:`` extend or override."""

    OPENAI = {"id": "openai", "type": "openai", "credential_ref": "env:XMG_OPENAI_KEY", "default_model": "gpt-4o"}

    @pytest.fixture(autouse=True)
    def _openai(self, monkeypatch):
        pytest.importorskip("langchain_openai")
        monkeypatch.setenv("XMG_OPENAI_KEY", "sk-test")
        monkeypatch.setenv("XMG_LOCAL_KEY", "s3cret")

    @staticmethod
    def _provider(entry):
        from autolangchat.providers.openai import OpenAIProvider

        (config,) = _parse(entry)
        return config, OpenAIProvider(config)

    def test_the_packaged_catalog_needs_no_declared_models(self):
        config, provider = self._provider(self.OPENAI)

        assert config.models == () and config.available_models == ()
        assert {"gpt-4o", "o3"} <= {profile.ref.model_id for profile in provider.list_models()}
        assert provider.get_profile(ModelRef("openai", "gpt-4o")).max_output_tokens == 16384

    @pytest.mark.parametrize("field", ["default_model", "fallback_model"])
    def test_a_model_outside_the_catalog_fails_at_startup(self, field):
        with pytest.raises(ConfigurationError, match=f"{field} 'gpt-4o-typo' is not a recognized OpenAI model"):
            _parse({**self.OPENAI, field: "gpt-4o-typo"})
        with pytest.raises(ConfigurationError, match="available_models contains unrecognized.*gpt-4o-typo"):
            _parse({**self.OPENAI, "available_models": ["gpt-4o", "gpt-4o-typo"]})

    def test_declared_models_override_only_the_fields_they_set_and_add_new_ids(self):
        entry = {
            **self.OPENAI,
            "models": [
                {
                    "id": "gpt-4o",
                    "max_output_tokens": 4096,
                    "pricing": {"input_per_million": 1, "output_per_million": 2},
                },
                {"id": "ft:gpt-4o:acme", "max_input_tokens": 64000},
            ],
        }
        config, provider = self._provider({**entry, "default_model": "ft:gpt-4o:acme"})

        overridden = provider.get_profile(ModelRef("openai", "gpt-4o"))
        assert overridden.max_output_tokens == 4096 and overridden.pricing.input_per_million == 1
        assert (overridden.name, overridden.max_input_tokens) == ("GPT-4o", 128000)
        assert overridden.supports_temperature and overridden.tool_calling
        added = provider.get_profile(ModelRef("openai", "ft:gpt-4o:acme"))
        assert (added.family, added.max_input_tokens) == ("openai", 64000)
        assert config.available_models == ()  # the whole catalog is still offered
        assert provider.accepts_model(ModelRef("openai", "ft:gpt-4o:acme"))
        assert not provider.accepts_model(ModelRef("openai", "ft:gpt-4o:typo"))

    def test_declared_prices_reach_the_pricing_table_only_for_openai_entries(self):
        from autolangchat.usage.pricing import declared_pricing_table

        priced = {"id": "gpt-4o", "pricing": {"input_per_million": 1, "output_per_million": 2}}
        (config,) = _parse({**self.OPENAI, "models": [priced, {"id": "gpt-4o-mini"}]})

        table = declared_pricing_table([config])
        assert list(table["openai"]["models"]) == ["openai:gpt-4o"]
        assert declared_pricing_table([_parse({**COMPAT, "models": [{"id": "llama"}]})[0]]) == {}

    def test_an_empty_family_is_ignored_so_a_declared_price_is_found(self):
        from autolangchat.usage.pricing import declared_pricing_table

        model = {"id": "gpt-4o", "family": "", "pricing": {"input_per_million": 1, "output_per_million": 2}}
        added = {"id": "ft:gpt-4o:acme", "family": " ", "pricing": {"input_per_million": 3, "output_per_million": 4}}
        config, provider = self._provider({**self.OPENAI, "models": [model, added]})

        assert provider.get_profile(ModelRef("openai", "gpt-4o")).family == "openai"
        assert provider.get_profile(ModelRef("openai", "ft:gpt-4o:acme")).family == "openai"
        assert set(declared_pricing_table([config])["openai"]["models"]) == {"openai:gpt-4o", "openai:ft:gpt-4o:acme"}

    def test_available_models_narrow_the_catalog(self):
        config, _provider = self._provider({**self.OPENAI, "available_models": ["gpt-4o", "o3"]})
        assert config.available_models == ("gpt-4o", "o3")

    def test_a_declared_openai_compatible_catalog_is_strict(self):
        _config, provider = self._provider(TestDeclaredModels.CATALOG)
        assert provider.accepts_model(ModelRef("local", "llama"))
        assert not provider.accepts_model(ModelRef("local", "llama-typo"))


class TestHttpConnectionOptions:
    def test_proxy_and_discovery(self, monkeypatch):
        monkeypatch.setenv("XMG_LOCAL_KEY", "s3cret")
        (plain,) = _parse(COMPAT)
        (configured,) = _parse({**COMPAT, "proxy": "http://proxy.internal:911", "discovery": True})

        assert (plain.proxy, plain.discovery) == (None, False)
        assert (configured.proxy, configured.discovery) == ("http://proxy.internal:911", True)
        assert "proxy.internal" not in repr(configured)

    @pytest.mark.parametrize(
        "proxy,message",
        [
            ("socks5://proxy:1080", "proxy: .*must be an http\\(s\\) URL"),
            ("http://user:pass@proxy:911", "proxy: .*must not contain credentials"),
            ("http://user@proxy:911", "proxy: .*must not contain credentials"),
        ],
    )
    def test_invalid_proxies_fail_without_echoing_the_value(self, proxy, message, monkeypatch):
        monkeypatch.setenv("XMG_LOCAL_KEY", "s3cret")
        with pytest.raises(ConfigurationError, match=message) as excinfo:
            _parse({**COMPAT, "proxy": proxy})
        assert "pass" not in str(excinfo.value)

    def test_tls_trust_is_not_an_entry_option(self):
        with pytest.raises(ConfigurationError, match="ca_bundle: Extra inputs are not permitted"):
            _parse({**COMPAT, "ca_bundle": "/etc/ssl/ca.pem"})

    def test_bedrock_entries_reject_proxy(self):
        with pytest.raises(ConfigurationError, match="proxy: Extra inputs are not permitted"):
            _parse({**BEDROCK, "proxy": "http://proxy:911"})


class TestCredentials:
    def test_unset_env_secret_fails_naming_the_provider(self):
        with pytest.raises(ConfigurationError, match="'local'.*env:XMG_LOCAL_KEY"):
            _parse(COMPAT)

    def test_a_pasted_secret_is_not_echoed(self):
        with pytest.raises(ConfigurationError) as exc_info:
            _parse({**COMPAT, "credential_ref": "sk-pasted-secret"})
        assert "sk-pasted-secret" not in str(exc_info.value)

    def test_secrets_never_appear_in_repr(self, monkeypatch):
        monkeypatch.setenv("XMG_LOCAL_KEY", "s3cret-value")
        configs = _parse({**COMPAT, "headers": {"X-Team": "header-value"}})
        assert "s3cret-value" not in repr(configs)
        assert "header-value" not in repr(configs)

    def test_header_values_may_reference_the_environment(self, monkeypatch):
        monkeypatch.setenv("XMG_GATEWAY_KEY", "gw-s3cret")
        (config,) = _parse(
            {**COMPAT, "credential_ref": "ambient", "headers": {"X-Team": "a", "api-key": "env:XMG_GATEWAY_KEY"}}
        )

        assert dict(config.headers) == {"X-Team": "a"}
        assert config.secret_headers["api-key"].get_secret_value() == "gw-s3cret"
        assert "gw-s3cret" not in repr(config) and "XMG_GATEWAY_KEY" not in repr(config)

    def test_an_unset_header_variable_fails_naming_the_provider_and_header(self, monkeypatch):
        monkeypatch.delenv("XMG_GATEWAY_KEY", raising=False)
        with pytest.raises(ConfigurationError, match="provider 'local': header 'api-key': .*XMG_GATEWAY_KEY"):
            _parse({**COMPAT, "credential_ref": "ambient", "headers": {"api-key": "env:XMG_GATEWAY_KEY"}})

    def test_validation_errors_do_not_echo_values(self):
        with pytest.raises(ConfigurationError) as exc_info:
            _parse({**BEDROCK, "region": 123, "credential_ref": "ambient", "default_model": "super-secret-model"})
        assert "super-secret-model" not in str(exc_info.value)


class TestAwsCredentials:
    REFS = {
        "aws_access_key_id": "env:XMG_AK",
        "aws_secret_access_key": "env:XMG_SK",
        "aws_session_token": "env:XMG_ST",
    }

    @pytest.fixture(autouse=True)
    def _clean_aws_environment(self, monkeypatch):
        for name in (
            "AWS_ACCESS_KEY_ID",
            "AWS_SECRET_ACCESS_KEY",
            "AWS_SESSION_TOKEN",
            "AWS_PROFILE",
            "XMG_AK",
            "XMG_SK",
            "XMG_ST",
        ):
            monkeypatch.delenv(name, raising=False)

    def _env_file(self, text):
        with open(".env.test", "w", encoding="utf-8") as handle:  # the cwd is a temp dir; this is the pytest env file
            handle.write(text)

    def test_the_entry_can_reference_its_own_variables(self, monkeypatch):
        monkeypatch.setenv("XMG_AK", "AKIAEXAMPLE")
        monkeypatch.setenv("XMG_SK", "secret-example")
        monkeypatch.setenv("XMG_ST", "token-example")
        (config,) = _parse({**BEDROCK, **self.REFS})

        creds = config.aws_credentials
        assert creds.access_key_id.get_secret_value() == "AKIAEXAMPLE"
        assert creds.secret_access_key.get_secret_value() == "secret-example"
        assert creds.session_token.get_secret_value() == "token-example"
        assert "AKIAEXAMPLE" not in repr(config) and "secret-example" not in repr(config)

    def test_the_references_may_point_into_the_env_file(self):
        self._env_file("XMG_AK=AKIAFILE\nXMG_SK=secret-file\n")
        (config,) = _parse({**BEDROCK, **{k: v for k, v in self.REFS.items() if k != "aws_session_token"}})
        assert config.aws_credentials.access_key_id.get_secret_value() == "AKIAFILE"
        assert config.aws_credentials.session_token is None

    @pytest.mark.parametrize(
        "fields,message",
        [
            (
                {"aws_access_key_id": "AKIAPASTED", "aws_secret_access_key": "env:XMG_SK"},
                "must be an env:<VAR> reference",
            ),
            ({"aws_access_key_id": "env:XMG_AK"}, "must be set together"),
            ({"aws_session_token": "env:XMG_ST"}, "needs aws_access_key_id"),
        ],
    )
    def test_invalid_references_fail_without_echoing_values(self, fields, message, monkeypatch):
        monkeypatch.setenv("XMG_AK", "AKIAEXAMPLE")
        monkeypatch.setenv("XMG_SK", "secret-example")
        monkeypatch.setenv("XMG_ST", "token-example")
        with pytest.raises(ConfigurationError, match=message) as excinfo:
            _parse({**BEDROCK, **fields})
        assert "AKIAPASTED" not in str(excinfo.value)

    def test_an_unset_variable_fails_naming_the_provider_and_field(self, monkeypatch):
        monkeypatch.setenv("XMG_AK", "AKIAEXAMPLE")
        with pytest.raises(ConfigurationError, match="provider 'bedrock': aws_secret_access_key: .*XMG_SK"):
            _parse({**BEDROCK, **self.REFS})

    def test_aws_variables_in_the_env_file_are_used_when_the_process_has_none(self):
        self._env_file("AWS_ACCESS_KEY_ID=AKIAFILE\nAWS_SECRET_ACCESS_KEY=secret-file\nAWS_SESSION_TOKEN=token-file\n")
        (config,) = _parse(BEDROCK)
        creds = config.aws_credentials
        assert creds.access_key_id.get_secret_value() == "AKIAFILE"
        assert creds.session_token.get_secret_value() == "token-file"
        assert "AKIAFILE" not in repr(config)

    def test_the_process_environment_wins_over_the_env_file(self, monkeypatch):
        self._env_file("AWS_ACCESS_KEY_ID=AKIAFILE\nAWS_SECRET_ACCESS_KEY=secret-file\n")
        monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIAPROCESS")  # boto3 reads the process environment itself
        (config,) = _parse(BEDROCK)
        assert config.aws_credentials is None

    def test_an_explicit_aws_profile_is_not_overridden_by_the_env_file(self, monkeypatch):
        self._env_file("AWS_ACCESS_KEY_ID=AKIAFILE\nAWS_SECRET_ACCESS_KEY=secret-file\n")
        monkeypatch.setenv("AWS_PROFILE", "prod")
        (config,) = _parse(BEDROCK)
        assert config.aws_credentials is None

    def test_the_entry_wins_over_the_env_file(self, monkeypatch):
        self._env_file("AWS_ACCESS_KEY_ID=AKIAFILE\nAWS_SECRET_ACCESS_KEY=secret-file\n")
        monkeypatch.setenv("XMG_AK", "AKIAENTRY")
        monkeypatch.setenv("XMG_SK", "secret-entry")
        (config,) = _parse({**BEDROCK, "aws_access_key_id": "env:XMG_AK", "aws_secret_access_key": "env:XMG_SK"})
        assert config.aws_credentials.access_key_id.get_secret_value() == "AKIAENTRY"

    def test_without_any_keys_the_aws_chain_applies(self):
        (config,) = _parse(BEDROCK)
        assert config.aws_credentials is None

    def test_other_types_reject_aws_fields(self, monkeypatch):
        monkeypatch.setenv("XMG_LOCAL_KEY", "k")
        with pytest.raises(ConfigurationError, match="aws_access_key_id: Extra inputs are not permitted"):
            _parse({**COMPAT, "aws_access_key_id": "env:XMG_AK"})

    def test_static_keys_satisfy_the_startup_credential_check(self, monkeypatch):
        from autolangchat.providers import validate_provider_credentials

        self._env_file("AWS_ACCESS_KEY_ID=AKIAFILE\nAWS_SECRET_ACCESS_KEY=secret-file\n")
        configs = _parse(BEDROCK)
        with patch("boto3.Session", side_effect=AssertionError("the AWS chain must not be consulted")):
            validate_provider_credentials(configs)

    def test_the_keys_reach_every_bedrock_client(self):
        from pydantic import SecretStr

        from autolangchat.model_capabilities import _build_bedrock_control_client
        from autolangchat.providers import ModelRef
        from autolangchat.providers.base import AwsCredentials
        from autolangchat.providers.bedrock import BedrockProvider

        creds = AwsCredentials(SecretStr("AKIAFILE"), SecretStr("secret-file"), SecretStr("token-file"))
        (config,) = _parse(BEDROCK)
        provider = BedrockProvider(dataclasses.replace(config, aws_credentials=creds))

        with patch("langchain_aws.ChatBedrockConverse") as chat:
            provider.build_chat_model(ModelRef("bedrock", SONNET), ChatModelParams())
        assert chat.call_args.kwargs["aws_access_key_id"] is creds.access_key_id
        assert chat.call_args.kwargs["aws_session_token"] is creds.session_token

        with patch("boto3.client") as client:
            _build_bedrock_control_client("us-east-1", creds)
        assert client.call_args.kwargs["aws_secret_access_key"] == "secret-file"

        with patch("boto3.Session") as session:
            from autolangchat.rag.bedrock_embeddings import BedrockEmbeddingClient

            BedrockEmbeddingClient(SimpleNamespace(timeout=30), "us-east-1", creds)._runtime_client()
        assert session.call_args.kwargs == creds.boto3_kwargs()

    def test_without_keys_no_client_gets_credentials(self):
        from autolangchat.providers import ModelRef
        from autolangchat.providers.bedrock import BedrockProvider

        (config,) = _parse(BEDROCK)
        with patch("langchain_aws.ChatBedrockConverse") as chat:
            BedrockProvider(config).build_chat_model(ModelRef("bedrock", SONNET), ChatModelParams())
        assert not {"aws_access_key_id", "aws_secret_access_key", "aws_session_token"} & set(chat.call_args.kwargs)


class TestSources:
    def test_nothing_configured_returns_none(self):
        assert load_provider_configs({}) is None
        assert load_provider_configs({"AUTOCHAT_PROVIDERS": "  "}) is None

    def test_inline_json(self):
        configs = load_provider_configs({"AUTOCHAT_PROVIDERS": json.dumps([BEDROCK])})
        assert [c.id for c in configs] == ["bedrock"]

    @pytest.mark.parametrize(
        "name,content",
        [
            ("providers.json", json.dumps([BEDROCK])),
            ("providers.yaml", "- " + "\n  ".join(f"{k}: {v}" for k, v in BEDROCK.items())),
        ],
    )
    def test_files(self, tmp_path, name, content):
        path = tmp_path / name
        path.write_text(content, encoding="utf-8")
        configs = load_provider_configs({"AUTOCHAT_PROVIDERS_FILE": str(path)})
        assert [c.id for c in configs] == ["bedrock"]

    def test_both_sources_fail(self, tmp_path):
        path = tmp_path / "providers.json"
        path.write_text(json.dumps([BEDROCK]))
        with pytest.raises(ConfigurationError, match="only one"):
            load_provider_configs({"AUTOCHAT_PROVIDERS": json.dumps([BEDROCK]), "AUTOCHAT_PROVIDERS_FILE": str(path)})

    def test_missing_file_fails(self, tmp_path):
        with pytest.raises(ConfigurationError, match="Cannot read"):
            load_provider_configs({"AUTOCHAT_PROVIDERS_FILE": str(tmp_path / "missing.yaml")})

    @pytest.mark.parametrize(
        "name,content", [("bad.json", '[{"id": "x",'), ("bad.yaml", "- id: [unclosed secret-token")]
    )
    def test_malformed_files_fail_without_echoing_content(self, tmp_path, name, content):
        path = tmp_path / name
        path.write_text(content)
        with pytest.raises(ConfigurationError) as exc_info:
            load_provider_configs({"AUTOCHAT_PROVIDERS_FILE": str(path)})
        assert "secret-token" not in str(exc_info.value)

    def test_settings_are_also_read_from_the_env_file(self, tmp_path, monkeypatch):
        (tmp_path / ".env.test").write_text(f"AUTOCHAT_PROVIDERS={json.dumps([BEDROCK])}\n", encoding="utf-8")
        monkeypatch.chdir(tmp_path)
        assert [c.id for c in active_provider_configs()] == ["bedrock"]
        assert active_provider_configs()[0].region == "us-east-1"

    def test_the_process_environment_wins_over_the_env_file(self, tmp_path, monkeypatch):
        (tmp_path / ".env.test").write_text(f"AUTOCHAT_PROVIDERS={json.dumps([BEDROCK])}\n", encoding="utf-8")
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("AUTOCHAT_PROVIDERS", json.dumps([BEDROCK | {"id": "from-env"}]))
        assert [c.id for c in active_provider_configs()] == ["from-env"]

    def test_an_old_family_value_points_to_the_replacement_setting(self):
        with pytest.raises(ConfigurationError, match="AUTOCHAT_MODEL_FAMILY"):
            load_provider_configs({"AUTOCHAT_PROVIDERS": "Anthropic,Meta"})

    def test_malformed_inline_json_fails(self):
        with pytest.raises(ConfigurationError, match="not valid JSON"):
            load_provider_configs({"AUTOCHAT_PROVIDERS": "[{"})


class TestRegistryIntegration:
    def test_without_a_provider_list_the_single_bedrock_entry_remains(self):
        assert [c.id for c in active_provider_configs()] == ["bedrock"]
        assert get_provider_registry().ids == ["bedrock"]

    def test_the_registry_and_model_keys_use_the_configured_list(self, monkeypatch):
        monkeypatch.setenv(
            "AUTOCHAT_PROVIDERS", json.dumps([{**BEDROCK, "id": "aws", "default": True}, BEDROCK | {"id": "other"}])
        )
        registry = get_provider_registry()
        assert registry.ids == ["aws", "other"]
        assert registry.default_id == "aws"
        assert registry.describe() == [{"id": "aws", "label": "Bedrock"}, {"id": "other", "label": "Bedrock"}]
        assert normalize_model_key("aws:some-model") == "some-model"
        assert normalize_model_key("other:some-model") == "other:some-model"

    def test_the_list_is_loaded_once_until_a_setting_changes(self, monkeypatch):
        monkeypatch.setenv("AUTOCHAT_PROVIDERS", json.dumps([BEDROCK]))
        first = active_provider_configs()
        assert active_provider_configs() is first
        monkeypatch.setenv("AUTOCHAT_PROVIDERS", json.dumps([BEDROCK | {"id": "second"}]))
        assert [c.id for c in active_provider_configs()] == ["second"]

    def test_an_invalid_list_fails_registry_construction(self, monkeypatch):
        monkeypatch.setenv("AUTOCHAT_PROVIDERS", json.dumps([{"id": "x", "type": "bedrock"}]))
        with pytest.raises(ConfigurationError, match="region"):
            get_provider_registry()


def _chat_config(monkeypatch, *entries, **env):
    monkeypatch.setenv("AUTOCHAT_PROVIDERS", json.dumps(list(entries)))
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    return ChatConfig()


class TestChatConfigFromTheDefaultProvider:
    def test_model_settings_come_from_the_default_entry(self, monkeypatch):
        config = _chat_config(
            monkeypatch,
            {**BEDROCK, "default_model": "us.anthropic.claude-opus-4-8"},
            {
                **BEDROCK,
                "id": "second",
                "default": True,
                "default_model": "us.anthropic.claude-sonnet-5",
                "fallback_model": "us.anthropic.claude-opus-4-8",
                "available_models": ["us.anthropic.claude-sonnet-5", "us.anthropic.claude-opus-4-8"],
                "default_region": "us",
            },
        )

        assert config.model_id == "us.anthropic.claude-sonnet-5"
        assert config.fallback_model == "us.anthropic.claude-opus-4-8"
        assert config.available_models == ["us.anthropic.claude-sonnet-5", "us.anthropic.claude-opus-4-8"]
        assert config.default_region == "us"

    def test_the_first_entry_is_the_default_without_a_flag(self, monkeypatch):
        config = _chat_config(monkeypatch, {**BEDROCK, "default_model": "us.anthropic.claude-opus-4-8"})
        assert config.model_id == "us.anthropic.claude-opus-4-8"
        assert config.fallback_model is None and config.available_models is None

    @pytest.mark.parametrize("name", ["MODEL_ID", "model_id", "FALLBACK_MODEL", "AVAILABLE_MODELS", "DEFAULT_REGION"])
    def test_plain_environment_variables_do_not_set_derived_values(self, monkeypatch, name):
        config = _chat_config(monkeypatch, {**BEDROCK, "default_model": "us.anthropic.claude-opus-4-8"}, **{name: "x"})
        assert config.model_id == "us.anthropic.claude-opus-4-8"
        assert config.fallback_model is None and config.available_models is None
        assert config.default_region == "global"

    @pytest.mark.parametrize(
        "variable,entry_field",
        [
            ("AUTOCHAT_MODEL_ID", "default_model"),
            ("AUTOCHAT_FALLBACK_MODEL", "fallback_model"),
            ("AUTOCHAT_AVAILABLE_MODELS", "available_models"),
            ("AUTOCHAT_DEFAULT_REGION", "default_region"),
        ],
    )
    def test_removed_global_settings_fail_startup(self, monkeypatch, variable, entry_field):
        with pytest.raises(ValidationError, match=f"{variable} has been removed; set {entry_field}"):
            _chat_config(monkeypatch, BEDROCK, **{variable: "us.anthropic.claude-sonnet-5"})

    def test_aws_variables_no_longer_configure_anything(self, monkeypatch):
        config = _chat_config(monkeypatch, REAL_BEDROCK, AWS_REGION="eu-west-1", AWS_ACCESS_KEY_ID="AKIA")
        assert not hasattr(config, "aws_region") and not hasattr(config, "aws_access_key_id")
        assert not hasattr(config, "get_aws_config")

    def test_bedrock_models_are_checked_against_the_catalog(self, monkeypatch):
        with pytest.raises(ConfigurationError, match="not a recognized Bedrock model profile"):
            _chat_config(monkeypatch, {**BEDROCK, "default_model": "not-a-real-model"})

    def test_other_provider_types_have_no_catalog_yet(self, monkeypatch):
        monkeypatch.setenv("XMG_LOCAL_KEY", "s3cret")
        config = _chat_config(monkeypatch, {**COMPAT, "default": True, "default_model": "any-served-model"})
        assert config.model_id == "any-served-model"

    def test_runtime_overrides_still_apply_on_top(self, monkeypatch):
        config = _chat_config(monkeypatch, BEDROCK | {"default_model": "us.anthropic.claude-opus-4-8"})
        assert config.model_copy(update={"model_id": "us.anthropic.claude-sonnet-5"}).model_id == (
            "us.anthropic.claude-sonnet-5"
        )

    def test_provider_secrets_are_not_part_of_the_config(self, monkeypatch):
        monkeypatch.setenv("XMG_LOCAL_KEY", "s3cret-value")
        config = _chat_config(monkeypatch, REAL_BEDROCK, {**COMPAT})
        assert "s3cret-value" not in repr(config) and "s3cret-value" not in json.dumps(config.model_dump(), default=str)


class TestLoadConfigOverrides:
    def test_model_overrides_apply_to_the_derived_values(self, monkeypatch):
        monkeypatch.setenv(
            "AUTOCHAT_PROVIDERS", json.dumps([BEDROCK | {"default_model": "us.anthropic.claude-opus-4-8"}])
        )
        config = load_config(
            model_id="anthropic.claude-sonnet-5", default_region="us", fallback_model="anthropic.claude-opus-4-8"
        )
        assert config.default_region == "us"
        assert config.model_id == "us.anthropic.claude-sonnet-5"
        assert config.fallback_model == "us.anthropic.claude-opus-4-8"
        assert load_config(temperature=0.2).model_id == "us.anthropic.claude-opus-4-8"

    def test_the_aws_region_override_was_removed(self, monkeypatch):
        monkeypatch.setenv("AUTOCHAT_PROVIDERS", json.dumps([BEDROCK]))
        with pytest.raises(ConfigurationError, match="region"):
            load_config(aws_region="eu-west-1")


class _ChatOnlyProvider(BaseModelProvider):
    """Stands in for an OpenAI-compatible adapter, which does not exist yet and has no embeddings."""

    type = "openai_compatible"


class TestKnowledgeBaseEmbeddingProvider:
    """With RAG enabled, KB_EMBEDDING_MODEL must resolve to a provider that supports embeddings."""

    @pytest.fixture
    def compat_default(self, monkeypatch):
        monkeypatch.setenv("XMG_LOCAL_KEY", "s3cret")
        monkeypatch.setenv(
            "AUTOCHAT_PROVIDERS",
            json.dumps([{**COMPAT, "default": True}, REAL_BEDROCK]),
        )
        original = dict(_PROVIDER_TYPES)
        register_provider_type("openai_compatible", lambda config, settings: _ChatOnlyProvider(config))
        yield
        _PROVIDER_TYPES.clear()
        _PROVIDER_TYPES.update(original)

    def test_a_bare_embedding_model_on_a_provider_without_embeddings_fails(self, compat_default, monkeypatch):
        monkeypatch.setenv("ENABLE_RAG", "true")
        with patch("boto3.Session"), pytest.raises(ConfigurationError, match="provider 'local'.*no embeddings support"):
            validate_config(ChatConfig())

    def test_a_bedrock_prefixed_embedding_model_is_accepted(self, compat_default, monkeypatch):
        monkeypatch.setenv("ENABLE_RAG", "true")
        monkeypatch.setenv("KB_EMBEDDING_MODEL", "bedrock:amazon.titan-embed-text-v1")
        with patch("boto3.Session"):
            validate_config(ChatConfig())

    def test_a_model_wider_or_narrower_than_the_embedding_column_is_rejected(self, compat_default, monkeypatch):
        monkeypatch.setenv("ENABLE_RAG", "true")
        monkeypatch.setenv("KB_EMBEDDING_MODEL", "bedrock:amazon.titan-embed-text-v2:0")
        with patch("boto3.Session"), pytest.raises(ConfigurationError, match="1024-dimensional.*holds 1536"):
            validate_config(ChatConfig())
        monkeypatch.setenv("AUTOCHAT_KB_STORAGE_TYPE", "pgvector")
        monkeypatch.setenv("AUTOCHAT_KB_EMBEDDING_DIMENSIONS", "1024")
        with patch("boto3.Session"):
            validate_config(ChatConfig())

    def test_the_check_is_skipped_when_rag_is_disabled(self, compat_default):
        with patch("boto3.Session"):
            validate_config(ChatConfig())

    def test_require_embeddings_resolves_the_provider(self, compat_default):
        registry = get_provider_registry()
        assert registry.require_embeddings("bedrock:amazon.titan-embed-text-v2:0") == ModelRef(
            "bedrock", "amazon.titan-embed-text-v2:0"
        )
        with pytest.raises(ConfigurationError, match="no embeddings support"):
            registry.require_embeddings("amazon.titan-embed-text-v2:0")


class TestStartupFailures:
    def test_no_configured_provider_fails_startup(self):
        with pytest.raises(ConfigurationError, match="No LLM provider is configured.*AUTOCHAT_PROVIDERS_FILE"):
            validate_config(ChatConfig())

    def test_a_configured_list_passes_when_credentials_resolve(self, monkeypatch):
        monkeypatch.setenv("AUTOCHAT_PROVIDERS", json.dumps([REAL_BEDROCK]))
        with patch("boto3.Session") as session:
            session.return_value.get_credentials.return_value = object()
            validate_config(ChatConfig())

    def test_bedrock_with_ambient_credentials_works_with_an_iam_role_and_no_static_keys(self, monkeypatch):
        for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setenv("AUTOCHAT_PROVIDERS", json.dumps([REAL_BEDROCK]))
        with patch("boto3.Session") as session:
            session.return_value.get_credentials.return_value = SimpleNamespace(method="iam-role")
            validate_config(ChatConfig())
        session.assert_called_once_with()  # no static keys passed

    def test_missing_ambient_credentials_fail_startup(self, monkeypatch):
        monkeypatch.setenv("AUTOCHAT_PROVIDERS", json.dumps([REAL_BEDROCK]))
        with patch("boto3.Session") as session:
            session.return_value.get_credentials.return_value = None
            with pytest.raises(ConfigurationError, match="AWS credentials not found"):
                validate_config(ChatConfig())

    def test_boto3_errors_are_reported_as_configuration_errors(self, monkeypatch):
        monkeypatch.setenv("AUTOCHAT_PROVIDERS", json.dumps([REAL_BEDROCK]))
        with patch("boto3.Session", side_effect=RuntimeError("profile not found")):
            with pytest.raises(ConfigurationError, match="AWS configuration error: profile not found"):
                validate_config(ChatConfig())

    def test_the_aws_check_is_skipped_without_an_ambient_bedrock_provider(self, monkeypatch):
        monkeypatch.setenv("XMG_LOCAL_KEY", "s3cret")
        monkeypatch.setenv("AUTOCHAT_PROVIDERS", json.dumps([{**COMPAT, "default": True}]))
        with patch("boto3.Session", side_effect=AssertionError("boto3 must not be consulted")):
            validate_config(ChatConfig())

    @pytest.mark.parametrize(
        "providers,message",
        [
            ([], "non-empty list"),
            ([REAL_BEDROCK, REAL_BEDROCK], "Duplicate LLM provider id"),
            ([{**REAL_BEDROCK, "default": True}, {**REAL_BEDROCK, "id": "b", "default": True}], "Only one"),
            ([{**REAL_BEDROCK, "type": "azure"}], "unknown or missing type"),
            ([{k: v for k, v in COMPAT.items() if k != "base_url"}], "base_url"),
        ],
    )
    def test_schema_errors_fail_before_any_model_is_used(self, monkeypatch, providers, message):
        monkeypatch.setenv("XMG_LOCAL_KEY", "s3cret")
        monkeypatch.setenv("AUTOCHAT_PROVIDERS", json.dumps(providers))
        with pytest.raises(ConfigurationError, match=message):
            ChatConfig()

    def test_an_unresolved_env_secret_fails_startup(self, monkeypatch):
        monkeypatch.setenv("AUTOCHAT_PROVIDERS", json.dumps([COMPAT]))
        with pytest.raises(ConfigurationError, match="XMG_LOCAL_KEY"):
            ChatConfig()


SECRET = "s3cret-token-value"


class TestSecretsNeverLeave:
    @pytest.fixture
    def secret_provider(self, monkeypatch):
        monkeypatch.setenv("XMG_LOCAL_KEY", SECRET)
        monkeypatch.setenv("AUTOCHAT_PROVIDERS", json.dumps([REAL_BEDROCK | {"default": True}, COMPAT]))

    def test_loading_logs_ids_but_never_secrets(self, secret_provider, caplog):
        with caplog.at_level(logging.DEBUG):
            configs = active_provider_configs()
        assert [c.id for c in configs] == ["bedrock", "local"]
        assert SECRET not in caplog.text and SECRET not in repr(configs)

    def test_error_messages_never_contain_secrets(self, monkeypatch):
        monkeypatch.setenv("XMG_LOCAL_KEY", SECRET)
        with pytest.raises(ConfigurationError) as exc_info:
            _parse({**COMPAT, "base_url": f"ftp://{SECRET}"})
        assert SECRET not in str(exc_info.value)

    def test_the_bootstrap_config_payload_never_contains_them(self, secret_provider):
        from tests.test_chat_bootstrap_config_route import _make_bare_plugin

        plugin = _make_bare_plugin(ChatConfig())
        response = TestClient(plugin.app).get("/chat/config")
        assert response.status_code == 200
        assert SECRET not in response.text and "XMG_LOCAL_KEY" not in response.text

    @pytest.mark.parametrize("failure", [None, RuntimeError("provider down")])
    def test_the_health_response_exposes_only_model_and_region(self, secret_provider, failure):
        from tests.test_chat_bootstrap_config_route import _make_bare_plugin

        plugin = _make_bare_plugin(ChatConfig())
        registry = MagicMock()
        registry.health = AsyncMock(side_effect=failure)
        registry.redact_error.side_effect = lambda _model, exc: str(exc)
        with patch("autolangchat.plugin.get_provider_registry", return_value=registry):
            body = TestClient(plugin.app).get("/chat/health").json()

        assert SECRET not in json.dumps(body)
        assert body["llm"]["region"] == "us-east-1"
        assert set(body["config"]) == {"model_id", "region", "ui_enabled", "max_sessions"}

    def test_ui_model_payloads_and_config_dumps_never_contain_them(self, secret_provider):
        config = ChatConfig()
        serialized = json.dumps(
            [
                config.get_available_models_for_ui(),
                config.get_available_models_grouped_for_ui(),
                config.model_dump(),
            ],
            default=str,
        )
        assert SECRET not in serialized and "XMG_LOCAL_KEY" not in serialized
        assert SECRET not in repr(config)


class TestBedrockEntryParity:
    """A provider entry produces the same request kwargs the removed AWS_* settings did."""

    @pytest.mark.parametrize("region", ["us-east-1", "eu-central-1"])
    @pytest.mark.parametrize("model_id", ["us.anthropic.claude-sonnet-5", "meta.llama3-3-70b-instruct-v1:0"])
    def test_entry_region_and_model_settings_drive_the_kwargs(self, monkeypatch, region, model_id):
        monkeypatch.setenv("AUTOCHAT_PROVIDERS", json.dumps([REAL_BEDROCK | {"region": region}]))
        config = ChatConfig()
        provider = get_provider_registry(config).default
        kwargs = provider.chat_model_kwargs(ModelRef("bedrock", model_id), ChatModelParams.from_config(config))

        assert kwargs == build_bedrock_kwargs(model_id, config, region_name=region)
        assert kwargs["region_name"] == region
        assert "aws_access_key_id" not in kwargs and "aws_secret_access_key" not in kwargs


class TestReviewFollowUps:
    @pytest.fixture
    def dynamic_overrides(self, monkeypatch):
        monkeypatch.setenv("AUTOCHAT_PROVIDERS", json.dumps([REAL_BEDROCK]))
        monkeypatch.setenv("AUTOCHAT_ENABLE_DYNAMIC_OVERRIDES", "true")
        return ChatConfig()

    @pytest.mark.parametrize("value", ["bedrock:", "bedrock: ", "openai:x", "nope"])
    def test_malformed_override_model_ids_are_rejected_not_raised(self, dynamic_overrides, value):
        valid, rejected = dynamic_overrides.validate_overrides({"model_id": value})
        assert valid == {} and len(rejected) == 1

    def test_the_provider_list_is_not_reparsed_per_call(self, monkeypatch, tmp_path):
        (tmp_path / ".env.test").write_text(f"AUTOCHAT_PROVIDERS={json.dumps([BEDROCK])}\n", encoding="utf-8")
        first = active_provider_configs()
        with patch("dotenv.dotenv_values", side_effect=AssertionError("the .env file must not be re-parsed")):
            for _ in range(50):
                assert active_provider_configs() is first
                get_provider_registry()

    def test_a_changed_env_file_or_provider_file_is_picked_up(self, monkeypatch, tmp_path):
        env_file = tmp_path / ".env.test"
        env_file.write_text(f"AUTOCHAT_PROVIDERS={json.dumps([BEDROCK])}\n", encoding="utf-8")
        assert [c.id for c in active_provider_configs()] == ["bedrock"]
        env_file.write_text(f"AUTOCHAT_PROVIDERS={json.dumps([BEDROCK | {'id': 'renamed'}])}\n  \n", encoding="utf-8")
        assert [c.id for c in active_provider_configs()] == ["renamed"]

        providers_file = tmp_path / "providers.json"
        providers_file.write_text(json.dumps([BEDROCK | {"id": "from-file"}]), encoding="utf-8")
        monkeypatch.setenv("AUTOCHAT_PROVIDERS_FILE", str(providers_file))
        monkeypatch.delenv("AUTOCHAT_PROVIDERS", raising=False)
        env_file.write_text("", encoding="utf-8")
        assert [c.id for c in active_provider_configs()] == ["from-file"]
        providers_file.write_text(json.dumps([BEDROCK | {"id": "edited"}]), encoding="utf-8")
        os.utime(providers_file, ns=(1, providers_file.stat().st_mtime_ns + 10**9))
        assert [c.id for c in active_provider_configs()] == ["edited"]

    def test_kb_populate_requires_a_configured_provider(self, caplog):
        import asyncio

        from autolangchat.commands.kb import kb_populate

        with caplog.at_level(logging.ERROR):
            assert (
                asyncio.run(kb_populate(force=True, config=ChatConfig().model_copy(update={"enable_rag": True})))
                is False
            )
        assert "No LLM provider is configured" in caplog.text


class TestEnvCredentialFromDotenv:
    """``env:<VAR>`` reads the process environment first, then the default .env file."""

    def test_a_key_kept_only_in_the_env_file_is_found(self, tmp_path):
        (tmp_path / ".env.test").write_text(f"XMG_LOCAL_KEY={SECRET}\n", encoding="utf-8")
        configs = _parse(COMPAT)
        assert configs[0].credential.get_secret_value() == SECRET
        assert SECRET not in repr(configs)

    def test_the_process_environment_wins_over_the_env_file(self, tmp_path, monkeypatch):
        (tmp_path / ".env.test").write_text("XMG_LOCAL_KEY=from-file\n", encoding="utf-8")
        monkeypatch.setenv("XMG_LOCAL_KEY", "from-process")
        assert _parse(COMPAT)[0].credential.get_secret_value() == "from-process"

    @pytest.mark.parametrize("content", ["", "XMG_LOCAL_KEY=\n", "# XMG_LOCAL_KEY=commented\n"])
    def test_unset_in_both_places_still_fails(self, tmp_path, content):
        (tmp_path / ".env.test").write_text(content, encoding="utf-8")
        with pytest.raises(ConfigurationError, match="XMG_LOCAL_KEY"):
            _parse(COMPAT)

    def test_editing_the_env_file_reloads_the_provider_list(self, tmp_path, monkeypatch):
        env_file = tmp_path / ".env.test"
        env_file.write_text(f"AUTOCHAT_PROVIDERS={json.dumps([COMPAT])}\nXMG_LOCAL_KEY=first\n", encoding="utf-8")
        assert active_provider_configs()[0].credential.get_secret_value() == "first"
        env_file.write_text(f"AUTOCHAT_PROVIDERS={json.dumps([COMPAT])}\nXMG_LOCAL_KEY=second-key\n", encoding="utf-8")
        assert active_provider_configs()[0].credential.get_secret_value() == "second-key"


SECONDARY = {**BEDROCK, "id": "secondary", "region": "eu-west-1", "default_region": "eu", "default": False}


class TestPullRequestReviewRound:
    """Copilot review of PR 241: secondary providers, unavailable adapters, RAG overrides, per-entry catalogs."""

    @pytest.fixture
    def two_bedrock(self, monkeypatch):
        monkeypatch.setenv("AUTOCHAT_PROVIDERS", json.dumps([BEDROCK | {"default": True}, SECONDARY]))
        monkeypatch.setenv("AUTOCHAT_ENABLE_DYNAMIC_OVERRIDES", "true")
        return ChatConfig()

    # 1: provider-qualified models resolve their limits through their own provider
    def test_a_provider_qualified_model_has_truncation_thresholds_and_output_cap(self, two_bedrock):
        valid, rejected = two_bedrock.validate_overrides({"model_id": f"secondary:{SONNET}"})
        assert rejected == [] and valid["model_id"] == f"secondary:{SONNET}"
        effective = two_bedrock.model_copy(update=valid)
        assert effective.single_msg_length_threshold == two_bedrock.single_msg_length_threshold
        assert effective.history_total_length_threshold > 0

    def test_the_max_tokens_cap_applies_to_a_provider_qualified_model(self, two_bedrock):
        cap = get_max_output_tokens(SONNET)
        valid, rejected = two_bedrock.validate_overrides({"model_id": f"secondary:{SONNET}", "max_tokens": cap + 1})
        assert "max_tokens" not in valid and any("exceeds model" in reason for reason in rejected)

    # 2: an entry without an adapter doesn't break the others
    def test_an_entry_without_an_adapter_is_unavailable_not_fatal(self, monkeypatch, caplog):
        monkeypatch.delitem(_PROVIDER_TYPES, "openai_compatible")
        monkeypatch.setenv("XMG_LOCAL_KEY", "s3cret")
        monkeypatch.setenv("AUTOCHAT_PROVIDERS", json.dumps([BEDROCK | {"default": True}, COMPAT]))
        with caplog.at_level(logging.WARNING):
            registry = get_provider_registry()
        assert registry.ids == ["bedrock", "local"] and registry.default_id == "bedrock"
        assert registry.capabilities(SONNET).tool_calling is True  # Bedrock keeps working
        assert "provider 'local'" in caplog.text.lower() or "'local'" in caplog.text
        assert registry.describe() == [{"id": "bedrock", "label": "Bedrock"}, {"id": "local", "label": "Local"}]
        with pytest.raises(ConfigurationError, match="Provider 'local'.*unavailable"):
            registry.build_chat_model("local:llama", ChatModelParams())
        with pytest.raises(ConfigurationError, match="unavailable"):
            registry.build_embeddings("local:llama")

    def test_an_unavailable_default_provider_fails_startup(self, monkeypatch):
        monkeypatch.delitem(_PROVIDER_TYPES, "openai_compatible")
        monkeypatch.setenv("XMG_LOCAL_KEY", "s3cret")
        monkeypatch.setenv("AUTOCHAT_PROVIDERS", json.dumps([{**COMPAT, "default": True}, REAL_BEDROCK]))
        with pytest.raises(ConfigurationError, match="default provider 'local' has type 'openai_compatible'"):
            get_provider_registry()

    # 3: an enable_rag override needs a client that can serve it
    def test_the_embedding_client_exists_when_an_override_could_enable_rag(self, monkeypatch):
        monkeypatch.setenv("AUTOCHAT_PROVIDERS", json.dumps([REAL_BEDROCK]))
        monkeypatch.setenv("AUTOCHAT_ENABLE_DYNAMIC_OVERRIDES", "true")
        assert ChatConfig().embeddings_available() is True
        valid, rejected = ChatConfig().validate_overrides({"enable_rag": True})
        assert valid == {"enable_rag": True} and rejected == []

    def test_an_enable_rag_override_is_rejected_when_embeddings_are_unavailable(self, monkeypatch):
        monkeypatch.setenv("XMG_LOCAL_KEY", "s3cret")
        monkeypatch.setenv("AUTOCHAT_PROVIDERS", json.dumps([REAL_BEDROCK | {"default": True}, COMPAT]))
        monkeypatch.setenv("AUTOCHAT_ENABLE_DYNAMIC_OVERRIDES", "true")
        monkeypatch.setenv("KB_EMBEDDING_MODEL", "local:embed-model")
        config = ChatConfig()
        valid, rejected = config.validate_overrides({"enable_rag": True})
        assert valid == {} and any("no embeddings support" in reason for reason in rejected)
        assert config.validate_overrides({"enable_rag": False}) == ({"enable_rag": False}, [])

    def test_an_enable_rag_override_is_rejected_when_the_column_cannot_hold_the_vectors(self, monkeypatch):
        monkeypatch.setenv("AUTOCHAT_PROVIDERS", json.dumps([REAL_BEDROCK]))
        monkeypatch.setenv("AUTOCHAT_ENABLE_DYNAMIC_OVERRIDES", "true")
        monkeypatch.setenv("KB_EMBEDDING_MODEL", "amazon.titan-embed-text-v2:0")  # 1024 wide; SQLite holds 1536
        valid, rejected = ChatConfig().validate_overrides({"enable_rag": True})
        assert valid == {} and any("1024-dimensional" in reason for reason in rejected)

    def test_the_plugin_builds_the_client_for_a_possible_override_only(self, monkeypatch, tmp_path):
        from fastapi import FastAPI

        from autolangchat.plugin import AutoLangChatPlugin

        monkeypatch.setenv("AUTOCHAT_PROVIDERS", json.dumps([REAL_BEDROCK]))

        def client_for(**env):
            for name, value in env.items():
                monkeypatch.setenv(name, value)
            with patch("autolangchat.plugin.validate_config"), patch("autolangchat.rag.bedrock_embeddings.boto3"):
                return AutoLangChatPlugin(FastAPI(), ChatConfig()).embedding_client

        assert client_for() is None  # RAG off, overrides off: nothing could use it
        assert client_for(AUTOCHAT_ENABLE_DYNAMIC_OVERRIDES="true") is not None
        monkeypatch.delenv("AUTOCHAT_ENABLE_DYNAMIC_OVERRIDES")
        assert (
            client_for(ENABLE_RAG="true", KB_ALLOW_EMPTY="true", KB_DATABASE_PATH=str(tmp_path / "kb.db")) is not None
        )

    # 4: a secondary provider's default_region applies to the models it builds
    def test_a_secondary_providers_default_region_prefixes_its_bare_models(self, two_bedrock):
        provider = get_provider_registry(two_bedrock).get("secondary")
        bare = "anthropic.claude-sonnet-5"
        with patch("langchain_aws.ChatBedrockConverse") as chat_model:
            provider.build_chat_model(ModelRef("secondary", bare), ChatModelParams(max_tokens=60))
        assert chat_model.call_args.kwargs["model"] == f"eu.{bare}"
        assert chat_model.call_args.kwargs["region_name"] == "eu-west-1"

    def test_an_already_prefixed_or_profileless_model_is_left_alone(self, two_bedrock):
        provider = get_provider_registry(two_bedrock).get("secondary")
        for model_id in (f"us.{'anthropic.claude-sonnet-5'}", "meta.llama3-3-70b-instruct-v1:0"):
            with patch("langchain_aws.ChatBedrockConverse") as chat_model:
                provider.build_chat_model(ModelRef("secondary", model_id), ChatModelParams())
            assert chat_model.call_args.kwargs["model"] == model_id

    # 5: every entry's models are checked against its own catalog
    @pytest.mark.parametrize(
        "extra,message",
        [
            ({"default_model": "not-a-real-model"}, "'secondary': default_model 'not-a-real-model'"),
            ({"fallback_model": "also-bad"}, "'secondary': fallback_model 'also-bad'"),
            ({"available_models": [SONNET, "bad-one"]}, "'secondary': available_models.*bad-one"),
            ({"default_model": "secondary:"}, "default_model"),
        ],
    )
    def test_a_secondary_entrys_models_must_be_cataloged(self, extra, message):
        with pytest.raises(ConfigurationError, match=message):
            _parse(BEDROCK | {"default": True}, SECONDARY | extra)

    def test_provider_qualified_and_non_bedrock_models_are_checked_against_the_right_catalog(self, monkeypatch):
        monkeypatch.setenv("XMG_LOCAL_KEY", "s3cret")
        configs = _parse(
            BEDROCK | {"default": True, "available_models": [f"bedrock:{SONNET}", f"secondary:{OPUS}"]},
            SECONDARY,
            COMPAT | {"fallback_model": "whatever-the-endpoint-serves"},
        )
        assert [c.id for c in configs] == ["bedrock", "secondary", "local"]
        with pytest.raises(ConfigurationError, match="available_models"):
            _parse(BEDROCK | {"available_models": ["secondary:not-a-real-model"]}, SECONDARY)
