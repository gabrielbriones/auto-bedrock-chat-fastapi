"""XMGPLAT-12425 -- runtime provider selection: pairing rules, provider-scoped secondary models and the UI catalog."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from autolangchat.config import ChatConfig
from autolangchat.exceptions import ConfigurationError, ContextWindowExceededError
from autolangchat.graph.nodes.llm_call import llm_call_node
from autolangchat.providers.registry import active_provider_configs
from autolangchat.providers.selection import (
    fallback_model_for,
    is_local_inference,
    model_unavailable_reason,
    provider_default_model,
    provider_of,
    provider_unavailable_reason,
    resolve_selection,
    scoped_model,
)
from autolangchat.websocket_handler import WebSocketChatHandler

from .multi_provider import BEDROCK, HAIKU, LOCAL, LOCAL_KEY, QWEN, QWEN_SMALL, SONNET, install_providers


@pytest.fixture(autouse=True)
def _providers(monkeypatch):
    yield from install_providers(monkeypatch)


def _config(**update) -> ChatConfig:
    return ChatConfig().model_copy(update={"enable_dynamic_overrides": True, **update})


class TestProviderOf:
    @pytest.mark.parametrize(
        "model_id,provider",
        [
            (SONNET, "bedrock"),
            ("amazon.nova-pro-v1:0", "bedrock"),  # a Bedrock id with a colon is still a bare id
            (f"local:{QWEN}", "local"),
            ("retired:old-model", "retired"),  # a removed provider is never mistaken for the default
            ("", "bedrock"),
            (None, "bedrock"),
        ],
    )
    def test_provider_of(self, model_id, provider):
        assert provider_of(model_id) == provider

    def test_a_cataloged_bare_id_with_a_colon_belongs_to_the_default_provider(self, monkeypatch):
        gateway = {
            **LOCAL,
            "id": "gateway",
            "default": True,
            "default_model": "qwen3:8b",
            "fallback_model": None,
            "available_models": [],
            "models": [{"id": "qwen3:8b", "name": "Qwen3 8B", "family": "qwen"}],
        }
        gen = install_providers(monkeypatch, gateway)
        next(gen)
        try:
            assert provider_of("qwen3:8b") == "gateway"
            assert resolve_selection({"model_id": "qwen3:8b"}, "qwen3:8b") == ({"model_id": "qwen3:8b"}, [])
            assert provider_of("retired:old-model") == "retired"
        finally:
            next(gen, None)


class TestAvailability:
    def test_configured_providers_with_an_adapter_are_available(self):
        assert provider_unavailable_reason("bedrock") is None
        assert provider_unavailable_reason("local") is None

    @pytest.mark.parametrize(
        "provider,reason",
        [("openai", "is unavailable"), ("nope", "is not a configured provider"), (3, "is not a configured provider")],
    )
    def test_unselectable_providers(self, provider, reason):
        assert reason in provider_unavailable_reason(provider)

    @pytest.mark.parametrize(
        "model_id,reason",
        [
            (f"local:{QWEN}", None),
            (SONNET, None),
            ("local:gpt-9", "is not available on provider 'local'"),
            ("openai:gpt-5", "provider 'openai' is unavailable"),
            ("retired:old-model", "provider 'retired' is not a configured provider"),
        ],
    )
    def test_model_availability(self, model_id, reason):
        result = model_unavailable_reason(model_id)
        assert result is None if reason is None else reason in result

    def test_default_model_per_provider(self):
        config = _config()
        assert provider_default_model("bedrock", config) == config.model_id
        assert provider_default_model("local", config) == f"local:{QWEN}"


class TestResolveSelection:
    def test_only_provider_selects_its_default_model(self):
        assert resolve_selection({"provider": "local"}, SONNET, _config()) == (
            {"provider": "local", "model_id": f"local:{QWEN}"},
            [],
        )

    def test_only_model_id_uses_the_current_provider(self):
        assert resolve_selection({"model_id": QWEN_SMALL}, f"local:{QWEN}") == ({"model_id": f"local:{QWEN_SMALL}"}, [])
        assert resolve_selection({"model_id": HAIKU}, SONNET) == ({"model_id": HAIKU}, [])

    def test_a_stale_current_provider_counts_as_the_default(self):
        assert resolve_selection({"model_id": HAIKU}, "retired:old-model") == ({"model_id": HAIKU}, [])

    def test_a_bare_model_id_with_a_provider_belongs_to_that_provider(self):
        assert resolve_selection({"provider": "local", "model_id": QWEN_SMALL}, SONNET) == (
            {"provider": "local", "model_id": f"local:{QWEN_SMALL}"},
            [],
        )

    def test_a_default_provider_pair_keeps_the_bare_key(self):
        assert resolve_selection({"provider": "bedrock", "model_id": HAIKU}, f"local:{QWEN}") == (
            {"provider": "bedrock", "model_id": HAIKU},
            [],
        )

    @pytest.mark.parametrize("model_id", ["openai:gpt-5", "retired:old-model"])
    def test_a_model_of_an_unavailable_provider_is_rejected_on_its_own(self, model_id):
        overrides, reasons = resolve_selection({"model_id": model_id, "top_p": 0.5}, SONNET)
        assert overrides == {"top_p": 0.5}
        assert len(reasons) == 1 and "model selection was not applied" in reasons[0]

        valid, reasons = _config().validate_overrides({"model_id": model_id}, current_model_id=SONNET)
        assert valid == {} and len(reasons) == 1

    @pytest.mark.parametrize("model_id", ["", "local:", None])
    def test_malformed_model_in_a_pair_rejects_the_pair(self, model_id):
        overrides, reasons = resolve_selection({"provider": "local", "model_id": model_id, "top_p": 0.5}, SONNET)
        assert overrides == {"top_p": 0.5}
        assert len(reasons) == 1 and "not applied" in reasons[0]

    def test_validate_overrides_caps_max_tokens_against_the_current_providers_model(self):
        valid, reasons = _config().validate_overrides({"max_tokens": 9_000}, current_model_id=f"local:{QWEN}")
        assert valid == {}
        assert "local:qwen3-coder" in reasons[0] and "8192" in reasons[0]


class TestFallbackScoping:
    def test_default_provider_uses_its_fallback(self):
        assert fallback_model_for(_config()) == HAIKU

    def test_other_provider_uses_its_own_fallback(self):
        assert fallback_model_for(_config(model_id=f"local:{QWEN}")) == f"local:{QWEN_SMALL}"

    def test_provider_without_a_fallback_never_falls_back_to_another_providers_model(self, monkeypatch):
        local = {key: value for key, value in LOCAL.items() if key != "fallback_model"}
        gen = install_providers(monkeypatch, BEDROCK, local)
        next(gen)
        try:
            assert fallback_model_for(_config(model_id=f"local:{QWEN}")) is None
        finally:
            next(gen, None)

    @pytest.mark.asyncio
    async def test_context_overflow_on_another_provider_retries_with_that_providers_fallback(self):
        chat_config = _config(model_id=f"local:{QWEN}")
        failing = MagicMock()
        failing.ainvoke = AsyncMock(side_effect=Exception("Input is too long for requested model"))
        working = MagicMock()
        working.ainvoke = AsyncMock(return_value=_ai_message())

        with patch("autolangchat.graph.nodes.llm_call._build_llm", side_effect=[failing, failing, working]) as build:
            result = await llm_call_node(_state(), {"configurable": {"chat_config": chat_config}})

        assert build.call_args_list[2].args[0] == f"local:{QWEN_SMALL}"
        assert result["metadata"]["fallback_model"] == f"local:{QWEN_SMALL}"

    @pytest.mark.asyncio
    async def test_context_overflow_without_a_fallback_on_the_turns_provider_is_not_retried_elsewhere(
        self, monkeypatch
    ):
        local = {key: value for key, value in LOCAL.items() if key != "fallback_model"}
        gen = install_providers(monkeypatch, BEDROCK, local)
        next(gen)
        try:
            chat_config = _config(model_id=f"local:{QWEN}")
            failing = MagicMock()
            failing.ainvoke = AsyncMock(side_effect=Exception("Input is too long for requested model"))
            with patch("autolangchat.graph.nodes.llm_call._build_llm", return_value=failing) as build:
                with pytest.raises(ContextWindowExceededError):
                    await llm_call_node(_state(), {"configurable": {"chat_config": chat_config}})
            assert [call.args[0] for call in build.call_args_list] == [f"local:{QWEN}", f"local:{QWEN}"]
        finally:
            next(gen, None)


def _state():
    return {"messages": [{"role": "user", "content": "hi"}], "metadata": {}}


def _ai_message():
    message = MagicMock()
    message.content = "hello"
    message.tool_calls = []
    message.usage_metadata = None
    message.response_metadata = {}
    return message


class TestSecondaryModelsFollowTheTurnsProvider:
    @pytest.mark.parametrize(
        "configured,turn,expected",
        [
            (HAIKU, SONNET, HAIKU),
            (HAIKU, f"local:{QWEN}", f"local:{QWEN}"),
            (f"local:{QWEN_SMALL}", f"local:{QWEN}", f"local:{QWEN_SMALL}"),
            (None, f"local:{QWEN}", f"local:{QWEN}"),
        ],
    )
    def test_scoped_model(self, configured, turn, expected):
        # The summarizer runs scoped_model(summarization_model_id, turn model).
        assert scoped_model(configured, turn) == expected

    @pytest.mark.parametrize(
        "title_model,turn,expected",
        [
            (HAIKU, SONNET, HAIKU),
            (HAIKU, f"local:{QWEN}", HAIKU),  # a configured title model serves every provider's turns
            (None, HAIKU, HAIKU),
            (None, f"local:{QWEN_SMALL}", f"local:{QWEN_SMALL}"),
            (None, None, SONNET),
        ],
    )
    def test_titler_uses_the_configured_model_else_the_turns(self, title_model, turn, expected):
        handler = WebSocketChatHandler(
            session_manager=MagicMock(), config=_config(conversation_title_model_id=title_model), chat_graph=None
        )
        assert handler._title_model_id(turn) == expected


class TestProviderCatalogForUI:
    def test_only_available_providers_with_id_and_label_in_configuration_order(self):
        catalog = _config().get_provider_catalog_for_ui()

        assert catalog["providers"] == [
            {"id": "bedrock", "label": "Amazon Bedrock", "local_inference": False},
            {"id": "local", "label": "Local gateway", "local_inference": False},
        ]
        assert catalog["default_provider"] == "bedrock"
        assert set(catalog["provider_models"]) == {"bedrock", "local"}

    def test_default_provider_offers_the_settings_catalog(self):
        config = _config()
        assert (
            config.get_provider_catalog_for_ui()["provider_models"]["bedrock"] == config.get_available_models_for_ui()
        )

    def test_other_providers_offer_their_tool_calling_models_with_the_default_first(self):
        models = _config().get_provider_catalog_for_ui()["provider_models"]["local"]

        assert models == [
            {
                "id": f"local:{QWEN}",
                "name": "Qwen3 Coder",
                "model_family": "Qwen",
                "supports_temperature": True,
                "max_input_tokens": None,
                "max_output_tokens": 8_192,
            },
            {
                "id": f"local:{QWEN_SMALL}",
                "name": "Qwen3 Small",
                "model_family": "Qwen",
                "supports_temperature": True,
                "max_input_tokens": None,
                "max_output_tokens": 4_096,
            },
        ]

    def test_available_models_of_the_entry_narrow_the_list(self, monkeypatch):
        gen = install_providers(monkeypatch, BEDROCK, {**LOCAL, "available_models": [QWEN_SMALL]})
        next(gen)
        try:
            models = _config().get_provider_catalog_for_ui()["provider_models"]["local"]
            assert [model["id"] for model in models] == [f"local:{QWEN}", f"local:{QWEN_SMALL}"]
        finally:
            next(gen, None)

    def test_declared_models_without_available_models_still_skip_non_tool_calling_ones(self, monkeypatch):
        local = {key: value for key, value in LOCAL.items() if key != "available_models"}
        gen = install_providers(monkeypatch, BEDROCK, local)
        next(gen)
        try:
            models = _config().get_provider_catalog_for_ui()["provider_models"]["local"]
            assert [model["id"] for model in models] == [f"local:{QWEN}", f"local:{QWEN_SMALL}"]
        finally:
            next(gen, None)

    def test_other_providers_models_follow_their_discovery(self):
        config = _config()
        config.set_invocable_model_ids({QWEN}, "local")
        models = config.get_provider_catalog_for_ui()["provider_models"]["local"]
        assert [model["id"] for model in models] == [f"local:{QWEN}"]

    def test_an_empty_discovery_intersection_leaves_other_providers_unfiltered(self):
        config = _config()
        config.set_invocable_model_ids({"unrelated"}, "local")
        models = config.get_provider_catalog_for_ui()["provider_models"]["local"]
        assert [model["id"] for model in models] == [f"local:{QWEN}", f"local:{QWEN_SMALL}"]

    def test_no_provider_details_beyond_id_and_label(self):
        text = str(_config().get_provider_catalog_for_ui())

        for secret in (LOCAL["base_url"], "gateway.internal", "tenant-7", LOCAL_KEY, "openai_compatible", "us-east-1"):
            assert secret not in text


class TestLocalInference:
    @pytest.fixture
    def local_inference(self, monkeypatch):
        yield from install_providers(monkeypatch, BEDROCK, {**LOCAL, "local_inference": True})

    def test_the_flag_defaults_to_false(self):
        assert not is_local_inference(SONNET)
        assert not is_local_inference(f"local:{QWEN}")

    def test_the_flag_follows_the_models_provider(self, local_inference):
        assert is_local_inference(f"local:{QWEN}")
        assert not is_local_inference(SONNET)

    def test_the_ui_catalog_names_local_inference_providers(self, local_inference):
        assert _config().get_provider_catalog_for_ui()["providers"] == [
            {"id": "bedrock", "label": "Amazon Bedrock", "local_inference": False},
            {"id": "local", "label": "Local gateway", "local_inference": True},
        ]

    def test_a_non_boolean_flag_is_rejected(self, monkeypatch):
        gen = install_providers(monkeypatch, BEDROCK, {**LOCAL, "local_inference": "maybe"})
        next(gen)
        try:
            with pytest.raises(ConfigurationError, match="local_inference"):
                active_provider_configs()
        finally:
            next(gen, None)
