"""WebSocket dynamic parameter override tests.

Covers `config_overrides`/`override_mode` on `chat` messages, the
`config_update`/`config_reset` message types, merge priority (per-message >
per-session > global), validation-rejection surfacing, the disabled feature
gate, and session overrides resetting on reconnect.
"""

import asyncio
import sys
from unittest.mock import AsyncMock, MagicMock

import pytest

# Sibling test modules install lightweight ``autolangchat`` package stubs into
# ``sys.modules`` at import time (see test_websocket_response_metadata.py).
# Drop stub entries so this file always gets the genuine package.
for _name in [n for n in list(sys.modules) if n == "autolangchat" or n.startswith("autolangchat.")]:
    if getattr(sys.modules.get(_name), "__spec__", None) is None:
        del sys.modules[_name]

from autolangchat.config import ChatConfig  # noqa: E402
from autolangchat.session_manager import ChatSession  # noqa: E402
from autolangchat.websocket_handler import WebSocketChatHandler  # noqa: E402

from .multi_provider import BEDROCK, LOCAL, QWEN, QWEN_SMALL, SONNET, install_providers  # noqa: E402


def _assistant_graph_state():
    return {
        "messages": [
            {
                "role": "assistant",
                "content": "hi",
                "tool_calls": [],
                "tool_results": [],
                "metadata": {"message_id": "msg-1"},
            }
        ],
        "metadata": {},
        "kb_results": [],
    }


def _make_handler(enable_dynamic_overrides=True, allowed_dynamic_overrides=None):
    # NOTE: ChatConfig fields all declare a pydantic ``alias`` (e.g.
    # AUTOCHAT_ENABLE_DYNAMIC_OVERRIDES), and pydantic-settings only accepts
    # the alias at construction time (no ``populate_by_name``) -- passing the
    # Python field name directly (``ChatConfig(enable_dynamic_overrides=True)``)
    # silently falls back to the default. Use ``model_copy(update=...)`` instead,
    # which updates by field name and matches how the handler itself builds
    # `effective_config`.
    config = ChatConfig().model_copy(
        update={
            "enable_dynamic_overrides": enable_dynamic_overrides,
            "allowed_dynamic_overrides": allowed_dynamic_overrides,
        }
    )

    session = ChatSession(session_id="session-123", websocket=MagicMock())

    session_manager = MagicMock()
    session_manager.get_session = AsyncMock(return_value=session)

    chat_graph = MagicMock()
    chat_graph.ainvoke = AsyncMock(return_value=_assistant_graph_state())

    handler = WebSocketChatHandler(
        session_manager=session_manager,
        config=config,
        chat_graph=chat_graph,
    )
    return handler, session


def _websocket():
    websocket = MagicMock()
    websocket.send_json = AsyncMock()
    return websocket


def _sent_messages(websocket):
    return [call.args[0] for call in websocket.send_json.call_args_list]


def _effective_config(handler):
    _, kwargs = handler.chat_graph.ainvoke.call_args
    return kwargs["config"]["configurable"]["chat_config"]


class TestChatMessageOverrides:
    def test_per_message_override_reaches_effective_config(self):
        handler, _ = _make_handler()
        websocket = _websocket()

        asyncio.run(
            handler._handle_chat_message(websocket, {"message": "hi", "config_overrides": {"temperature": 0.1}})
        )

        effective_config = _effective_config(handler)
        assert effective_config.temperature == 0.1
        # Global baked-in config is untouched
        assert handler.config.temperature == 0.7

    def test_message_mode_override_not_persisted_to_session(self):
        handler, session = _make_handler()
        websocket = _websocket()

        asyncio.run(
            handler._handle_chat_message(
                websocket,
                {"message": "hi", "config_overrides": {"temperature": 0.1}, "override_mode": "message"},
            )
        )

        assert session.metadata.get("config_overrides", {}) == {}

    def test_message_mode_override_does_not_leak_into_next_turn(self):
        """Regression test: a one-shot (`override_mode:
        "message"`) override must not affect turn N+1 -- the effective config
        is rebuilt fresh from the untouched global `self.config` every turn."""
        handler, session = _make_handler()
        websocket = _websocket()

        asyncio.run(
            handler._handle_chat_message(websocket, {"message": "hi", "config_overrides": {"temperature": 0.1}})
        )
        assert _effective_config(handler).temperature == 0.1

        asyncio.run(handler._handle_chat_message(websocket, {"message": "again"}))
        assert _effective_config(handler).temperature == 0.7
        assert session.metadata.get("config_overrides", {}) == {}
        # The global baked-in config was never mutated by the first turn.
        assert handler.config.temperature == 0.7

    def test_session_mode_override_persisted_and_applied_next_turn(self):
        handler, session = _make_handler()
        websocket = _websocket()

        asyncio.run(
            handler._handle_chat_message(
                websocket,
                {"message": "hi", "config_overrides": {"temperature": 0.2}, "override_mode": "session"},
            )
        )
        assert session.metadata["config_overrides"] == {"temperature": 0.2}

        # Next turn, with no overrides in the message itself, should still
        # apply the persisted session override.
        asyncio.run(handler._handle_chat_message(websocket, {"message": "again"}))
        assert _effective_config(handler).temperature == 0.2

    def test_merge_priority_message_overrides_session(self):
        handler, session = _make_handler()
        session.metadata["config_overrides"] = {"temperature": 0.2}
        websocket = _websocket()

        asyncio.run(
            handler._handle_chat_message(websocket, {"message": "hi", "config_overrides": {"temperature": 0.9}})
        )

        assert _effective_config(handler).temperature == 0.9

    def test_rejected_overrides_surfaced_in_response_without_failing_turn(self):
        handler, _ = _make_handler()
        websocket = _websocket()

        asyncio.run(
            handler._handle_chat_message(
                websocket,
                {"message": "hi", "config_overrides": {"temperature": 5.0, "enable_rag": True}},
            )
        )

        ai_responses = [m for m in _sent_messages(websocket) if m.get("type") == "ai_response"]
        assert ai_responses
        rejected = ai_responses[-1]["metadata"].get("rejected_overrides", [])
        assert any("temperature" in r for r in rejected)

        effective_config = _effective_config(handler)
        assert effective_config.enable_rag is True
        assert effective_config.temperature == 0.7  # rejected -> falls back to global default

    def test_disabled_feature_gate_ignores_all_overrides(self):
        handler, _ = _make_handler(enable_dynamic_overrides=False)
        websocket = _websocket()

        asyncio.run(
            handler._handle_chat_message(websocket, {"message": "hi", "config_overrides": {"temperature": 0.1}})
        )

        effective_config = _effective_config(handler)
        # A per-turn copy, so a tool rebind by another connection cannot change this turn's tools.
        assert effective_config is not handler.config
        assert effective_config == handler.config
        assert effective_config.temperature == 0.7

    def test_disabled_feature_gate_ignores_stale_session_overrides(self):
        """Regression test: a pre-existing
        session override must not be re-applied when enable_dynamic_overrides
        is off, even though _apply_config_overrides() itself never writes new
        overrides while disabled. Simulates a stale/pre-existing
        session.metadata["config_overrides"] entry directly, since that's the
        only way this state could arise (e.g. a future refactor or hot-toggle
        of the flag), and asserts the merge/read path clears it too."""
        handler, session = _make_handler(enable_dynamic_overrides=False)
        session.metadata["config_overrides"] = {"temperature": 0.1}
        websocket = _websocket()

        asyncio.run(handler._handle_chat_message(websocket, {"message": "hi"}))

        effective_config = _effective_config(handler)
        assert effective_config == handler.config
        assert effective_config.temperature == 0.7
        assert session.metadata.get("config_overrides", {}) == {}

    def test_large_message_reaches_graph_unchanged(self):
        handler, _ = _make_handler()
        websocket = _websocket()
        message = "\u00e9" * 1_048_577

        asyncio.run(handler._handle_chat_message(websocket, {"message": message}))

        handler.chat_graph.ainvoke.assert_awaited_once()
        assert handler.chat_graph.ainvoke.call_args.args[0] == {"user_message": message}
        assert not [frame for frame in _sent_messages(websocket) if frame.get("type") == "error"]

    def test_allowlist_restricts_overridable_params(self):
        handler, _ = _make_handler(allowed_dynamic_overrides=["temperature"])
        websocket = _websocket()

        asyncio.run(
            handler._handle_chat_message(
                websocket,
                {"message": "hi", "config_overrides": {"temperature": 0.3, "max_tokens": 100}},
            )
        )

        effective_config = _effective_config(handler)
        assert effective_config.temperature == 0.3
        assert effective_config.max_tokens == 4096  # rejected (not in allowlist) -> global default


class TestMalformedOverridePayloads:
    """Regression test: config_overrides and
    override_mode come directly from untrusted WebSocket JSON. A malformed
    payload must be rejected gracefully (with a clear reason) rather than
    raising -- which would otherwise abort the entire chat turn, not just the
    malformed override."""

    def test_non_dict_config_overrides_rejected_gracefully_in_chat_message(self):
        handler, _ = _make_handler()
        websocket = _websocket()

        # A list (or any non-dict) config_overrides must not crash the turn --
        # the chat message should still be processed normally.
        asyncio.run(
            handler._handle_chat_message(websocket, {"message": "hi", "config_overrides": ["not", "a", "dict"]})
        )

        ai_responses = [m for m in _sent_messages(websocket) if m.get("type") == "ai_response"]
        assert ai_responses
        assert not ai_responses[-1].get("error")
        rejected = ai_responses[-1]["metadata"].get("rejected_overrides", [])
        assert any("must be a JSON object" in r for r in rejected)

    def test_string_config_overrides_rejected_gracefully_in_config_update(self):
        handler, session = _make_handler()
        websocket = _websocket()

        asyncio.run(handler._handle_config_update(websocket, {"config_overrides": "not-a-dict"}))

        sent = _sent_messages(websocket)
        assert sent[-1]["type"] == "config_updated"
        assert sent[-1]["applied_overrides"] == {}
        assert any("must be a JSON object" in r for r in sent[-1]["rejected_overrides"])
        assert session.metadata.get("config_overrides", {}) == {}

    def test_invalid_override_mode_rejected_with_clear_reason(self):
        handler, session = _make_handler()
        websocket = _websocket()

        asyncio.run(
            handler._handle_config_update(
                websocket, {"config_overrides": {"temperature": 0.4}, "override_mode": "bogus"}
            )
        )

        sent = _sent_messages(websocket)
        assert sent[-1]["applied_overrides"] == {}
        assert any("override_mode" in r for r in sent[-1]["rejected_overrides"])
        # Not silently treated as "message" mode nor persisted as "session" mode.
        assert session.metadata.get("config_overrides", {}) == {}


class TestConfigUpdateMessage:
    def test_default_region_model_id_resolves_instead_of_erroring(self):
        # XMGPLAT-12046: the sidebar's "Default" region sends a bare model id.
        handler, session = _make_handler()
        handler.config = handler.config.model_copy(update={"default_region": "us"})
        websocket = _websocket()

        asyncio.run(
            handler._handle_config_update(websocket, {"config_overrides": {"model_id": "anthropic.claude-sonnet-5"}})
        )

        assert session.metadata["config_overrides"] == {"model_id": "us.anthropic.claude-sonnet-5"}
        sent = _sent_messages(websocket)
        assert sent[-1]["active_overrides"] == {"model_id": "us.anthropic.claude-sonnet-5"}
        assert sent[-1]["rejected_overrides"] == []

    def test_config_update_persists_session_overrides_by_default(self):
        handler, session = _make_handler()
        websocket = _websocket()

        asyncio.run(handler._handle_config_update(websocket, {"config_overrides": {"temperature": 0.4}}))

        assert session.metadata["config_overrides"] == {"temperature": 0.4}
        sent = _sent_messages(websocket)
        assert sent[-1]["type"] == "config_updated"
        assert sent[-1]["active_overrides"] == {"temperature": 0.4}
        assert sent[-1]["rejected_overrides"] == []

    def test_config_update_message_mode_does_not_persist(self):
        handler, session = _make_handler()
        websocket = _websocket()

        asyncio.run(
            handler._handle_config_update(
                websocket, {"config_overrides": {"temperature": 0.4}, "override_mode": "message"}
            )
        )

        assert session.metadata.get("config_overrides", {}) == {}

    def test_config_update_surfaces_rejections(self):
        handler, _ = _make_handler()
        websocket = _websocket()

        asyncio.run(handler._handle_config_update(websocket, {"config_overrides": {"bogus_param": 1}}))

        sent = _sent_messages(websocket)
        assert sent[-1]["type"] == "config_updated"
        assert sent[-1]["applied_overrides"] == {}
        assert any("bogus_param" in r for r in sent[-1]["rejected_overrides"])

    def test_config_update_disabled_feature_gate(self):
        handler, session = _make_handler(enable_dynamic_overrides=False)
        websocket = _websocket()

        asyncio.run(handler._handle_config_update(websocket, {"config_overrides": {"temperature": 0.4}}))

        assert session.metadata.get("config_overrides", {}) == {}
        sent = _sent_messages(websocket)
        assert sent[-1]["applied_overrides"] == {}
        assert len(sent[-1]["rejected_overrides"]) == 1


class TestConfigResetMessage:
    def test_config_reset_clears_session_overrides(self):
        handler, session = _make_handler()
        session.metadata["config_overrides"] = {"temperature": 0.9}
        websocket = _websocket()

        asyncio.run(handler._handle_config_reset(websocket, {}))

        assert session.metadata.get("config_overrides", {}) == {}
        sent = _sent_messages(websocket)
        assert sent[-1]["type"] == "config_updated"
        assert sent[-1]["active_overrides"] == {}

    def test_config_reset_next_turn_uses_global_defaults(self):
        handler, session = _make_handler()
        session.metadata["config_overrides"] = {"temperature": 0.9}
        websocket = _websocket()

        asyncio.run(handler._handle_config_reset(websocket, {}))
        asyncio.run(handler._handle_chat_message(websocket, {"message": "hi"}))

        assert _effective_config(handler).temperature == 0.7


class TestSessionOverridesResetOnReconnect:
    def test_new_session_has_no_config_overrides(self):
        """A fresh ChatSession (as created on (re)connect) starts with empty
        metadata, so session-level overrides from a prior connection do not
        carry over (in-memory only)."""
        session = ChatSession(session_id="new-session", websocket=MagicMock())
        assert session.metadata.get("config_overrides", {}) == {}


class TestProviderOverride:
    """XMGPLAT-12425: ``provider`` in ``config_overrides`` selects the provider a turn runs on."""

    @pytest.fixture(autouse=True)
    def _providers(self, monkeypatch):
        yield from install_providers(monkeypatch)

    @staticmethod
    def _turn(handler, overrides, mode="message"):
        websocket = _websocket()
        asyncio.run(
            handler._handle_chat_message(
                websocket, {"message": "hi", "config_overrides": overrides, "override_mode": mode}
            )
        )
        (response,) = [m for m in _sent_messages(websocket) if m.get("type") == "ai_response"]
        return _effective_config(handler), response["metadata"]

    def test_provider_runs_the_turn_on_its_default_model(self):
        handler, _ = _make_handler()

        config, metadata = self._turn(handler, {"provider": "local"})

        assert config.model_id == f"local:{QWEN}"
        assert (metadata["provider_id"], metadata["model_id"]) == ("local", f"local:{QWEN}")
        assert "rejected_overrides" not in metadata

    def test_no_provider_runs_the_turn_on_the_default_provider(self):
        handler, _ = _make_handler()

        config, metadata = self._turn(handler, {"temperature": 0.3})

        assert config.model_id == SONNET
        assert (metadata["provider_id"], metadata["model_id"]) == ("bedrock", SONNET)

    @pytest.mark.parametrize(
        "provider,reason", [("nope", "is not a configured provider"), ("openai", "is unavailable")]
    )
    def test_unknown_or_unavailable_provider_is_rejected_and_the_turn_runs_on_the_default(self, provider, reason):
        handler, session = _make_handler()

        config, metadata = self._turn(handler, {"provider": provider, "model_id": "gpt-5"}, mode="session")

        assert config.model_id == SONNET
        assert metadata["provider_id"] == "bedrock"
        assert any(provider in r and reason in r for r in metadata["rejected_overrides"])
        assert session.metadata.get("config_overrides", {}) == {}

    def test_model_id_alone_is_a_model_of_the_current_provider(self):
        handler, _ = _make_handler()
        self._turn(handler, {"provider": "local"}, mode="session")

        config, metadata = self._turn(handler, {"model_id": QWEN_SMALL})

        assert config.model_id == f"local:{QWEN_SMALL}"
        assert metadata["provider_id"] == "local"

    def test_model_id_alone_from_another_providers_catalog_is_rejected(self):
        handler, _ = _make_handler()
        self._turn(handler, {"provider": "local"}, mode="session")

        # A bare id belongs to the current provider, whose catalog has no Bedrock models.
        config, metadata = self._turn(handler, {"model_id": SONNET})

        assert config.model_id == f"local:{QWEN}"
        assert any("model_id" in r and "local" in r for r in metadata["rejected_overrides"])

    @pytest.mark.parametrize(
        "model_id,reason",
        [
            (f"bedrock:{SONNET}", "belongs to provider 'bedrock'"),
            ("gpt-9", "is not available on provider 'local'"),
        ],
    )
    def test_invalid_provider_and_model_pair_is_rejected(self, model_id, reason):
        handler, _ = _make_handler()

        config, metadata = self._turn(handler, {"provider": "local", "model_id": model_id})

        assert config.model_id == SONNET
        assert any(reason in r for r in metadata["rejected_overrides"])

    def test_reselecting_the_current_provider_keeps_the_current_model(self):
        handler, _ = _make_handler()
        self._turn(handler, {"provider": "local", "model_id": QWEN_SMALL}, mode="session")

        config, _ = self._turn(handler, {"provider": "local"})

        assert config.model_id == f"local:{QWEN_SMALL}"

    def test_switching_providers_mid_conversation_works_in_both_directions(self):
        handler, session = _make_handler()

        config, metadata = self._turn(handler, {"provider": "local"}, mode="session")
        assert (config.model_id, metadata["provider_id"]) == (f"local:{QWEN}", "local")
        config, metadata = self._turn(handler, {})
        assert (config.model_id, metadata["provider_id"]) == (f"local:{QWEN}", "local")

        config, metadata = self._turn(handler, {"provider": "bedrock"}, mode="session")
        assert (config.model_id, metadata["provider_id"]) == (SONNET, "bedrock")
        assert session.metadata["config_overrides"] == {"provider": "bedrock", "model_id": SONNET}

    def test_selecting_a_model_of_another_provider_replaces_the_session_provider(self):
        handler, session = _make_handler()
        self._turn(handler, {"provider": "local"}, mode="session")

        config, _ = self._turn(handler, {"model_id": f"bedrock:{SONNET}"}, mode="session")

        assert config.model_id == SONNET
        assert session.metadata["config_overrides"] == {"model_id": SONNET}

    def test_stale_provider_selection_falls_back_to_the_default_with_a_notice(self):
        handler, session = _make_handler()
        session.metadata["config_overrides"] = {
            "provider": "retired",
            "model_id": "retired:old-model",
            "temperature": 0.2,
        }

        config, metadata = self._turn(handler, {})

        assert (config.model_id, config.temperature) == (SONNET, 0.2)
        assert metadata["provider_id"] == "bedrock"
        assert any("retired" in r and "default provider" in r for r in metadata["rejected_overrides"])
        assert session.metadata["config_overrides"] == {"temperature": 0.2}

    def test_config_update_selects_the_provider_for_the_session(self):
        handler, session = _make_handler()
        websocket = _websocket()

        asyncio.run(handler._handle_config_update(websocket, {"config_overrides": {"provider": "local"}}))

        expected = {"provider": "local", "model_id": f"local:{QWEN}"}
        assert session.metadata["config_overrides"] == expected
        assert _sent_messages(websocket)[-1]["active_overrides"] == expected

    def test_provider_shares_the_model_id_allowlist_entry(self):
        handler, _ = _make_handler(allowed_dynamic_overrides=["temperature"])

        config, metadata = self._turn(handler, {"provider": "local"})

        assert config.model_id == SONNET
        assert any("allowed_dynamic_overrides" in r for r in metadata["rejected_overrides"])


class TestLocalInferenceProvider:
    """A ``local_inference`` provider's turns run with the default settings, whatever the session overrides."""

    @pytest.fixture(autouse=True)
    def _providers(self, monkeypatch):
        yield from install_providers(monkeypatch, BEDROCK, {**LOCAL, "local_inference": True})

    def test_setting_overrides_are_ignored_on_a_local_inference_model(self):
        handler, session = _make_handler()
        session.metadata["config_overrides"] = {"temperature": 0.2, "max_tokens": 1_000}

        asyncio.run(
            handler._handle_chat_message(_websocket(), {"message": "hi", "config_overrides": {"provider": "local"}})
        )

        config = _effective_config(handler)
        assert config.model_id == f"local:{QWEN}"
        assert (config.temperature, config.max_tokens) == (handler.config.temperature, handler.config.max_tokens)
        # Kept for when the user switches back to a provider that honours them.
        assert session.metadata["config_overrides"] == {"temperature": 0.2, "max_tokens": 1_000}

    def test_setting_overrides_still_apply_on_other_providers(self):
        handler, session = _make_handler()
        session.metadata["config_overrides"] = {"temperature": 0.2}

        asyncio.run(handler._handle_chat_message(_websocket(), {"message": "hi"}))

        assert _effective_config(handler).temperature == 0.2
