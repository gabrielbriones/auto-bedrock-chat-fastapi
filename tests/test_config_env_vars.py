"""AUTOCHAT_* environment variable tests.

Verifies that ChatConfig reads from AUTOCHAT_* env vars (not BEDROCK_*),
and that old BEDROCK_* vars are ignored.
"""

from __future__ import annotations

import os
from unittest.mock import patch

import pytest
from pydantic import ValidationError


def _load_config(**env_overrides):
    """Import-safe helper: load ChatConfig with a clean env patch."""
    base_env = {
        # Minimal required var so pydantic-settings is happy
        "AUTOCHAT_MODEL_ID": "us.anthropic.claude-sonnet-5",
    }
    base_env.update(env_overrides)
    with patch.dict(os.environ, base_env, clear=True):
        # Force re-import so pydantic-settings picks up the patched env
        from importlib import import_module, reload

        import autolangchat.config as cfg_mod

        reload(cfg_mod)
        return cfg_mod.ChatConfig()


class TestAutochatEnvVarPrefix:
    """AUTOCHAT_* vars are read; BEDROCK_* vars are ignored."""

    def test_model_id_from_autochat_var(self):
        config = _load_config(AUTOCHAT_MODEL_ID="us.anthropic.claude-haiku-4-5-20251001-v1:0")
        assert config.model_id == "us.anthropic.claude-haiku-4-5-20251001-v1:0"

    def test_bedrock_model_id_ignored(self):
        """BEDROCK_MODEL_ID must have no effect — config uses AUTOCHAT_MODEL_ID."""
        config = _load_config(
            AUTOCHAT_MODEL_ID="us.anthropic.claude-sonnet-5",
            BEDROCK_MODEL_ID="should-be-ignored",
        )
        assert config.model_id == "us.anthropic.claude-sonnet-5"

    def test_temperature_from_autochat_var(self):
        config = _load_config(AUTOCHAT_TEMPERATURE="0.3")
        assert abs(config.temperature - 0.3) < 1e-6

    def test_bedrock_temperature_ignored(self):
        config = _load_config(
            AUTOCHAT_TEMPERATURE="0.5",
            BEDROCK_TEMPERATURE="0.9",
        )
        assert abs(config.temperature - 0.5) < 1e-6

    def test_max_tokens_from_autochat_var(self):
        config = _load_config(AUTOCHAT_MAX_TOKENS="2048")
        assert config.max_tokens == 2048

    def test_log_level_from_autochat_var(self):
        config = _load_config(AUTOCHAT_LOG_LEVEL="DEBUG")
        assert config.log_level.upper() == "DEBUG"

    def test_system_prompt_from_autochat_var(self):
        config = _load_config(AUTOCHAT_SYSTEM_PROMPT="You are a helpful assistant.")
        assert config.system_prompt == "You are a helpful assistant."

    def test_sso_allowed_return_prefixes_default_to_ui_endpoint(self):
        config = _load_config(AUTOCHAT_UI_ENDPOINT="/custom/chat/ui")
        assert config.sso_allowed_return_prefixes == ["/custom/chat/ui"]

    def test_trailing_slash_ui_endpoint_is_canonicalized_for_sso(self):
        from autolangchat.plugin import AutoLangChatPlugin

        config = _load_config(AUTOCHAT_UI_ENDPOINT="/portal/ui/")
        assert config.ui_endpoint == "/portal/ui"
        assert config.sso_allowed_return_prefixes == ["/portal/ui"]

        plugin = object.__new__(AutoLangChatPlugin)
        plugin.config = config
        target = "/portal/ui?prompt=welcome"
        assert plugin._safe_return_to(target) == target

    @pytest.mark.parametrize("endpoint", ["/portal", "portal/ui", "//external/ui"])
    def test_ui_endpoint_must_use_ui_route(self, endpoint):
        with pytest.raises(ValidationError, match="ui_endpoint must be an absolute path ending in /ui"):
            _load_config(AUTOCHAT_UI_ENDPOINT=endpoint)

    def test_ui_dist_dir_defaults_to_none(self):
        config = _load_config()
        assert config.ui_dist_dir is None

    def test_ui_dist_dir_from_autochat_var(self):
        config = _load_config(AUTOCHAT_UI_DIST_DIR="/srv/spa")
        assert config.ui_dist_dir == "/srv/spa"

    def test_sso_allowed_return_prefixes_from_autochat_var(self):
        config = _load_config(AUTOCHAT_SSO_ALLOWED_RETURN_PREFIXES="/chat/ui,/ui")
        assert config.sso_allowed_return_prefixes == ["/chat/ui", "/ui"]

    def test_feedback_enabled_from_autochat_var(self):
        config = _load_config(AUTOCHAT_FEEDBACK_ENABLED="true")
        assert config.feedback_enabled is True

    def test_token_usage_enabled_defaults_to_false(self):
        """token_usage_enabled is opt-in (default off) so existing deployments
        don't get surprise writes."""
        config = _load_config()
        assert config.token_usage_enabled is False

    def test_token_usage_enabled_from_autochat_var(self):
        config = _load_config(AUTOCHAT_TOKEN_USAGE_ENABLED="true")
        assert config.token_usage_enabled is True

    def test_token_usage_storage_type_defaults_to_sqlite(self):
        config = _load_config()
        assert config.token_usage_storage_type == "sqlite"

    def test_token_usage_database_path_from_autochat_var(self):
        config = _load_config(AUTOCHAT_TOKEN_USAGE_DATABASE_PATH="/tmp/token_usage.db")
        assert config.token_usage_database_path == "/tmp/token_usage.db"

    def test_token_usage_postgres_url_from_autochat_var(self):
        config = _load_config(AUTOCHAT_TOKEN_USAGE_POSTGRES_URL="postgresql://x/db")
        assert config.token_usage_postgres_url == "postgresql://x/db"

    def test_token_usage_write_timeout_defaults_to_5_seconds(self):
        config = _load_config()
        assert config.token_usage_write_timeout == 5.0

    def test_token_usage_write_timeout_from_autochat_var(self):
        config = _load_config(AUTOCHAT_TOKEN_USAGE_WRITE_TIMEOUT="1.5")
        assert config.token_usage_write_timeout == 1.5

    def test_admin_enabled_from_autochat_var(self):
        config = _load_config(AUTOCHAT_ADMIN_ENABLED="true")
        assert config.admin_enabled is True

    def test_kb_storage_type_from_autochat_var(self):
        config = _load_config(AUTOCHAT_KB_STORAGE_TYPE="sqlite")
        assert config.kb_storage_type == "sqlite"

    def test_enable_rag_still_uses_unprefixed_name(self):
        """ENABLE_RAG keeps its name (no AUTOCHAT_ prefix) by design."""
        config = _load_config(ENABLE_RAG="true")
        assert config.enable_rag is True

    def test_llm_client_type_field_removed(self):
        """llm_client_type was removed; setting AUTOCHAT_LLM_CLIENT_TYPE has no effect."""
        config = _load_config(AUTOCHAT_LLM_CLIENT_TYPE="bedrock")
        assert not hasattr(config, "llm_client_type")

    def test_max_tool_calls_from_autochat_var(self):
        config = _load_config(AUTOCHAT_MAX_TOOL_CALLS="5")
        assert config.max_tool_calls == 5

    def test_session_timeout_from_autochat_var(self):
        config = _load_config(AUTOCHAT_SESSION_TIMEOUT="7200")
        assert config.session_timeout == 7200

    def test_aws_region_default(self):
        """AWS region has a sensible default when not set."""
        config = _load_config()
        assert config.aws_region  # non-empty string

    def test_kb_similarity_threshold_default(self):
        """Regression guard: kb_similarity_threshold's default must match its
        own Field description (previously drifted to 0.3 while the
        description still said 0.0 -- caught in peer review, not by a test)."""
        config = _load_config()
        assert config.kb_similarity_threshold == 0.3

    def test_kb_similarity_threshold_from_env_var(self):
        config = _load_config(KB_SIMILARITY_THRESHOLD="0.5")
        assert config.kb_similarity_threshold == 0.5

    def test_fallback_model_from_autochat_var(self):
        config = _load_config(AUTOCHAT_FALLBACK_MODEL="us.anthropic.claude-haiku-4-5-20251001-v1:0")
        assert config.fallback_model == "us.anthropic.claude-haiku-4-5-20251001-v1:0"

    def test_bedrock_fallback_model_ignored(self):
        config = _load_config(
            AUTOCHAT_FALLBACK_MODEL="us.anthropic.claude-opus-4-8",
            BEDROCK_FALLBACK_MODEL="should-be-ignored",
        )
        assert config.fallback_model == "us.anthropic.claude-opus-4-8"


class TestSummarizationEnvVars:
    """Separate model_id/temperature/max_tokens/top_p for the
    AI summarizer, independent of the main chat config."""

    def test_summarization_fields_default_to_none(self):
        config = _load_config()
        assert config.summarization_model_id is None
        assert config.summarization_temperature is None
        assert config.summarization_max_tokens is None
        assert config.summarization_top_p is None

    def test_summarization_model_id_from_autochat_var(self):
        config = _load_config(AUTOCHAT_SUMMARIZATION_MODEL_ID="us.anthropic.claude-haiku-4-5-20251001-v1:0")
        assert config.summarization_model_id == "us.anthropic.claude-haiku-4-5-20251001-v1:0"

    def test_summarization_temperature_from_autochat_var(self):
        config = _load_config(AUTOCHAT_SUMMARIZATION_TEMPERATURE="0.2")
        assert abs(config.summarization_temperature - 0.2) < 1e-6

    def test_summarization_max_tokens_from_autochat_var(self):
        config = _load_config(AUTOCHAT_SUMMARIZATION_MAX_TOKENS="512")
        assert config.summarization_max_tokens == 512

    def test_summarization_top_p_from_autochat_var(self):
        config = _load_config(AUTOCHAT_SUMMARIZATION_TOP_P="0.4")
        assert abs(config.summarization_top_p - 0.4) < 1e-6

    def test_summarization_temperature_out_of_range_rejected(self):
        with pytest.raises(ValidationError):
            _load_config(AUTOCHAT_SUMMARIZATION_TEMPERATURE="1.5")

    def test_summarization_temperature_below_range_rejected(self):
        with pytest.raises(ValidationError):
            _load_config(AUTOCHAT_SUMMARIZATION_TEMPERATURE="-0.1")

    def test_summarization_top_p_out_of_range_rejected(self):
        with pytest.raises(ValidationError):
            _load_config(AUTOCHAT_SUMMARIZATION_TOP_P="1.1")

    def test_summarization_max_tokens_non_positive_rejected(self):
        with pytest.raises(ValidationError):
            _load_config(AUTOCHAT_SUMMARIZATION_MAX_TOKENS="0")


class TestContextBudgetEnvVars:
    """AUTOCHAT_CONTEXT_BUDGET_SAFETY_FRACTION for the ContextBudget estimator (XMGPLAT-11843)."""

    def test_safety_fraction_defaults_to_ten_percent(self):
        config = _load_config()
        assert abs(config.context_budget_safety_fraction - 0.10) < 1e-9

    def test_safety_fraction_from_autochat_var(self):
        config = _load_config(AUTOCHAT_CONTEXT_BUDGET_SAFETY_FRACTION="0.25")
        assert abs(config.context_budget_safety_fraction - 0.25) < 1e-9

    @pytest.mark.parametrize("value", ["0.0", "0.5"])
    def test_safety_fraction_bounds_inclusive(self, value):
        config = _load_config(AUTOCHAT_CONTEXT_BUDGET_SAFETY_FRACTION=value)
        assert abs(config.context_budget_safety_fraction - float(value)) < 1e-9

    @pytest.mark.parametrize("value", ["-0.01", "0.51", "1.0"])
    def test_safety_fraction_out_of_range_rejected(self, value):
        with pytest.raises(ValidationError):
            _load_config(AUTOCHAT_CONTEXT_BUDGET_SAFETY_FRACTION=value)


class TestToolResponseMaxBytesEnvVar:
    def test_default_is_64_mib(self):
        assert _load_config().tool_response_max_bytes == 64 * 1024 * 1024

    def test_default_artifact_quotas_fit_an_archived_truncated_response(self):
        """The preprocess archive pass serializes a tool message's tool_results and its
        content mirror (about 2.1x the body for log text), so a capped response must fit."""
        config = _load_config()
        assert config.artifact_max_bytes_per_session >= 3 * config.tool_response_max_bytes
        assert config.artifact_max_bytes >= 2 * config.artifact_max_bytes_per_session

    def test_configurable_and_must_be_positive(self):
        assert _load_config(AUTOCHAT_TOOL_RESPONSE_MAX_BYTES="123").tool_response_max_bytes == 123
        with pytest.raises(ValidationError):
            _load_config(AUTOCHAT_TOOL_RESPONSE_MAX_BYTES="0")


class TestArtifactEnvVars:
    def test_enabled_by_default_and_can_be_disabled(self):
        assert _load_config().artifact_enabled is True
        assert _load_config(AUTOCHAT_ARTIFACT_ENABLED="false").artifact_enabled is False

    @pytest.mark.parametrize(
        "name,field",
        [
            ("AUTOCHAT_ARTIFACT_MAX_AGE_SECONDS", "artifact_max_age_seconds"),
            ("AUTOCHAT_ARTIFACT_MAX_BYTES_PER_SESSION", "artifact_max_bytes_per_session"),
            ("AUTOCHAT_ARTIFACT_MAX_ITEMS_PER_SESSION", "artifact_max_items_per_session"),
            ("AUTOCHAT_ARTIFACT_MAX_BYTES", "artifact_max_bytes"),
        ],
    )
    def test_positive_limits_are_configurable(self, name, field):
        assert getattr(_load_config(**{name: "123"}), field) == 123
        with pytest.raises(ValidationError):
            _load_config(**{name: "0"})

    @pytest.mark.parametrize(
        "name,field,ceiling",
        [
            ("AUTOCHAT_ARTIFACT_READ_MAX_LINES", "artifact_read_max_lines", 1000),
            ("AUTOCHAT_ARTIFACT_READ_MAX_BYTES", "artifact_read_max_bytes", 65536),
        ],
    )
    def test_read_caps_default_to_and_cannot_exceed_the_store_limits(self, name, field, ceiling):
        assert getattr(_load_config(), field) == ceiling
        assert getattr(_load_config(**{name: "50"}), field) == 50
        for value in ("0", str(ceiling + 1)):
            with pytest.raises(ValidationError):
                _load_config(**{name: value})


class TestParallelReplyEnvVars:
    @pytest.mark.parametrize(
        "name,field,default",
        [
            ("AUTOCHAT_MAX_PARALLEL_REPLIES_PER_CONNECTION", "max_parallel_replies_per_connection", 3),
            ("AUTOCHAT_MAX_PARALLEL_REPLIES_PER_USER", "max_parallel_replies_per_user", 6),
        ],
    )
    def test_positive_limits_with_defaults(self, name, field, default):
        assert getattr(_load_config(), field) == default
        assert getattr(_load_config(**{name: "7"}), field) == 7
        with pytest.raises(ValidationError):
            _load_config(**{name: "0"})


class TestSkillEnvVars:
    def test_persistence_enabled_by_default_and_can_be_disabled(self):
        assert _load_config().skills_persistence_enabled is True
        assert _load_config(AUTOCHAT_SKILLS_PERSISTENCE_ENABLED="false").skills_persistence_enabled is False

    @pytest.mark.parametrize(
        "name,field,default",
        [
            ("AUTOCHAT_SKILL_INSTRUCTIONS_MAX_CHARS", "skill_instructions_max_chars", 32000),
            ("AUTOCHAT_SKILL_DESCRIPTION_MAX_CHARS", "skill_description_max_chars", 300),
            ("AUTOCHAT_SKILL_MAX_PARAMETERS", "skill_max_parameters", 20),
            ("AUTOCHAT_SKILL_PARAM_VALUE_MAX_CHARS", "skill_param_value_max_chars", 4000),
            ("AUTOCHAT_SKILL_CATALOG_MAX_CHARS", "skill_catalog_max_chars", 4000),
        ],
    )
    def test_limits_have_defaults_and_must_be_positive(self, name, field, default):
        assert getattr(_load_config(), field) == default
        assert getattr(_load_config(**{name: "123"}), field) == 123
        with pytest.raises(ValidationError):
            _load_config(**{name: "0"})
