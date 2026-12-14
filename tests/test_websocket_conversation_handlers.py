"""Unit tests for conversation persistence in the WebSocket handler.

Covers ``WebSocketChatHandler``:

  (a) all six ``conversation_*`` message types dispatch to their handlers
      (mock store + checkpointer);
  (b) ``_handle_conversation_load`` reads history via ``chat_graph.aget_state``
      only — it never queries the conversation store for messages;
  (c) auth gating: ``conversation_persistence_disabled`` when not configured,
      ``unauthorized_conversation`` when the session has no ``user_id``;
  (d) IDOR protection: loading/deleting/renaming another user's conversation
      returns ``conversation_not_found`` (not a distinguishing 403);
  (e) ``conversation_history_unavailable`` only when a conversation has
      recorded turns (``message_count > 0``) but ``aget_state`` yields no
      checkpoint values — a zero-message conversation loads with an empty
      history instead;
  (f) lazy conversation creation on the first chat message, reused on
      subsequent turns, with ``record_turn`` called after each turn;
  (g) anonymous (no ``user_id``) connections never get persisted
      conversations even when the feature is enabled;
  (h) auto-titling: ``conversation_titled`` is broadcast after the
      fire-and-forget background task completes, exactly once per
      conversation.
  (i) regression: ``_active_thread_id`` (used by feedback/history/clear)
      falls back to ``session.session_id`` — not ``None`` — whenever
      ``_handle_chat_message`` itself would fall back to it (persistence
      enabled but no store wired, or an anonymous session), so those
      handlers don't report "no active conversation" for a thread chat is
      still actively writing to.
  (j) ``conversation_list`` rejects a ``limit`` above the 200 upper bound
      (mirrors the REST endpoint's cap) rather than allowing an
      unbounded response, and projects each item down to the documented
      ``{id, title, updated_at, message_count}`` shape rather than
      forwarding the full store row.
  (k) regression: a ``conversation_store.create_conversation`` failure
      (e.g. transient DB error) degrades to the legacy
      ``session_id``-as-``thread_id`` behavior for that turn — chat
      delivery still succeeds — rather than surfacing an error
      ``ai_response``.
"""

import asyncio
import uuid
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from autolangchat import websocket_handler
from autolangchat.artifacts import ArtifactError
from autolangchat.config import ChatConfig
from autolangchat.history import TOOL_LOOP_LEASE
from autolangchat.session_manager import ChatSessionManager
from autolangchat.usage.ledger import UsageLedger
from autolangchat.websocket_handler import WebSocketChatHandler


def _make_config(**overrides):
    config = MagicMock()
    config.timeout = 30.0
    config.model_id = "us.anthropic.claude-sonnet-4-6"
    config.require_tool_auth = False
    config.include_auth_info_in_prompts = False
    config.feedback_allow_anonymous = False
    config.conversation_persistence_enabled = True
    config.conversation_title_model_id = None
    config.artifact_max_age_seconds = 86400
    config.artifact_max_bytes_per_session = 16 * 1024 * 1024
    config.artifact_max_items_per_session = 128
    config.artifact_max_bytes = 128 * 1024 * 1024
    for key, value in overrides.items():
        setattr(config, key, value)
    return config


def _make_session(user_id="alice"):
    return SimpleNamespace(
        session_id="ws-session-1",
        user_id=user_id,
        credentials=None,
        auth_handler=None,
        metadata={},
    )


class _FakeCheckpointState:
    def __init__(self, values):
        self.values = values


def _make_chat_graph():
    """A chat_graph whose ``ainvoke`` appends to an in-memory per-thread
    checkpoint dict, and whose ``aget_state``/``aupdate_state`` read/write
    that same dict — close enough to LangGraph's real contract for these
    handler-level tests."""
    checkpoints = {}

    async def fake_ainvoke(inputs, config):
        thread_id = config["configurable"]["thread_id"]
        msgs = checkpoints.setdefault(thread_id, [])
        msgs.append({"role": "user", "content": inputs["user_message"], "metadata": {}})
        assistant_msg = {
            "role": "assistant",
            "content": f"Reply to: {inputs['user_message']}",
            "tool_calls": [],
            "tool_results": [],
            "metadata": {"message_id": f"msg-{len(msgs)}", "model_id": "test-model"},
        }
        msgs.append(assistant_msg)
        return {"messages": msgs, "metadata": {}, "kb_results": []}

    async def fake_aget_state(cfg):
        thread_id = cfg["configurable"]["thread_id"]
        if thread_id not in checkpoints:
            return _FakeCheckpointState(None)
        return _FakeCheckpointState({"messages": checkpoints[thread_id]})

    async def fake_aupdate_state(cfg, values):
        checkpoints[cfg["configurable"]["thread_id"]] = values.get("messages", [])

    graph = MagicMock()
    graph.ainvoke = AsyncMock(side_effect=fake_ainvoke)
    graph.aget_state = AsyncMock(side_effect=fake_aget_state)
    graph.aupdate_state = AsyncMock(side_effect=fake_aupdate_state)
    graph._checkpoints = checkpoints  # exposed for test assertions/setup
    return graph


def _make_handler(session, config=None, conversation_store=None, chat_graph=None):
    session_manager = MagicMock()
    session_manager.get_session = AsyncMock(return_value=session)
    return WebSocketChatHandler(
        session_manager=session_manager,
        config=config or _make_config(),
        chat_graph=chat_graph or _make_chat_graph(),
        conversation_store=conversation_store,
    )


def _new_ws():
    ws = MagicMock()
    ws.send_json = AsyncMock()
    return ws


def _sent(ws):
    return [c.args[0] for c in ws.send_json.call_args_list]


async def _make_store():
    from autolangchat.db import SQLiteConversationStore

    store = SQLiteConversationStore(db_path=":memory:")
    await store.open()
    return store


@pytest.mark.parametrize("deleted_thread", ["first", "second"])
async def test_conversation_switch_retains_artifacts_and_delete_purges_only_owned_thread(deleted_thread):
    conversations = await _make_store()
    config = ChatConfig().model_copy(update={"conversation_persistence_enabled": True})
    manager = ChatSessionManager(config)
    ws = _new_ws()
    ws.close = AsyncMock()
    handler = WebSocketChatHandler(
        session_manager=manager, config=config, chat_graph=_make_chat_graph(), conversation_store=conversations
    )
    try:
        await manager.create_session(ws, user_id="alice", is_authenticated=True)
        session = await manager.get_session(ws)
        artifacts = manager.artifact_store
        for thread in ("first", "second"):
            await conversations.create_conversation(thread, "alice")

        await handler._handle_conversation_load(ws, {"conversation_id": "first"})
        assert _sent(ws)[-1]["type"] == "conversation_loaded"
        first = artifacts.activate(session.connection_id, session.metadata["conversation_id"], session.user_id)
        first_handle = artifacts.put(first, "first payload", {})

        await handler._handle_conversation_load(ws, {"conversation_id": "second"})
        assert session.metadata["conversation_id"] == "second"
        with pytest.raises(ArtifactError):
            artifacts.read_region(first, first_handle)
        second = artifacts.activate(session.connection_id, session.metadata["conversation_id"], session.user_id)
        second_handle = artifacts.put(second, "second payload", {})
        with pytest.raises(ArtifactError):
            artifacts.read_region(second, first_handle)

        await handler._handle_conversation_new(ws, {})
        assert session.metadata["conversation_id"] is None
        with pytest.raises(ArtifactError):
            artifacts.read_region(second, second_handle)
        assert artifacts.statistics()["active_artifacts"] == 2

        for thread, handle in (("second", second_handle), ("first", first_handle)):
            await handler._handle_conversation_load(ws, {"conversation_id": thread})
            restored = artifacts.activate(session.connection_id, session.metadata["conversation_id"], session.user_id)
            assert artifacts.read_region(restored, handle)["text"] == f"{thread} payload"
        active_first = restored

        remote_scopes = {}
        for connection, user in (("another-alice", "alice"), ("bob", "bob")):
            artifacts.register_connection(connection, user)
            remote = artifacts.activate(connection, deleted_thread, user)
            remote_scopes[user] = (remote, artifacts.put(remote, "remote payload", {}))

        await handler._handle_conversation_delete(ws, {"conversation_id": deleted_thread})
        assert _sent(ws)[-1]["type"] == "conversation_deleted"
        assert await conversations.get_conversation(deleted_thread) is None
        assert artifacts.statistics()["active_artifacts"] == 2
        bob_scope, bob_handle = remote_scopes["bob"]
        assert artifacts.read_region(bob_scope, bob_handle)["text"] == "remote payload"
        alice_scope, alice_handle = remote_scopes["alice"]
        with pytest.raises(ArtifactError):
            artifacts.read_region(alice_scope, alice_handle)
        alice_scope = artifacts.activate(alice_scope.connection_id, deleted_thread, "alice")
        assert not artifacts.contains(alice_scope, alice_handle)

        if deleted_thread == "first":
            assert session.metadata["conversation_id"] is None
            with pytest.raises(ArtifactError):
                artifacts.read_region(active_first, first_handle)
            await handler._handle_conversation_load(ws, {"conversation_id": "second"})
            remaining_thread, remaining_handle = "second", second_handle
        else:
            assert session.metadata["conversation_id"] == "first"
            assert artifacts.read_region(active_first, first_handle)["text"] == "first payload"
            remaining_thread, remaining_handle = "first", first_handle
        remaining = artifacts.activate(session.connection_id, remaining_thread, "alice")
        assert artifacts.read_region(remaining, remaining_handle)["text"] == f"{remaining_thread} payload"
        deleted = artifacts.activate(session.connection_id, deleted_thread, "alice")
        assert not artifacts.contains(deleted, first_handle if deleted_thread == "first" else second_handle)
    finally:
        await handler.shutdown()
        await conversations.close()


# ---------------------------------------------------------------------------
# Dispatch: all six conversation_* message types
# ---------------------------------------------------------------------------


async def test_message_loop_dispatches_all_conversation_message_types():
    store = await _make_store()
    try:
        session = _make_session()
        handler = _make_handler(session, conversation_store=store)

        for message_type, extra_data in [
            ("conversation_list", {}),
            ("conversation_new", {}),
            ("conversation_load", {"conversation_id": "nonexistent"}),
            ("conversation_delete", {"conversation_id": "nonexistent"}),
            ("conversation_delete_bulk", {"conversation_ids": ["nonexistent"]}),
            ("conversation_delete_all", {}),
            ("conversation_rename", {"conversation_id": "nonexistent", "title": "x"}),
        ]:
            ws = _new_ws()
            ws.receive_text = AsyncMock(side_effect=[__import__("json").dumps({"type": message_type, **extra_data})])
            # Drive dispatch directly via the handler method the message
            # loop would call, to avoid needing a real WebSocketDisconnect
            # after one message.
            handler_method = getattr(handler, f"_handle_{message_type}")
            await handler_method(ws, extra_data)
            if message_type == "conversation_new":
                # By design, conversation_new sends no acknowledgment — it
                # just clears session state for the next lazy-create.
                assert ws.send_json.await_count == 0, "conversation_new should not send anything"
            else:
                assert ws.send_json.await_count >= 1, f"{message_type} sent nothing"
    finally:
        await store.close()


async def test_conversation_list_rejects_limit_above_upper_bound():
    """A client can't force a huge single-response allocation by requesting
    an enormous limit — the WebSocket path mirrors the REST endpoint's
    le=200 cap."""
    store = await _make_store()
    try:
        session = _make_session()
        handler = _make_handler(session, conversation_store=store)

        ws = _new_ws()
        await handler._handle_conversation_list(ws, {"limit": 100000})

        sent = _sent(ws)
        assert sent[0]["type"] == "conversation_error"
        assert sent[0]["code"] == "invalid_conversation_request"
    finally:
        await store.close()


async def test_conversation_list_accepts_limit_at_upper_bound():
    store = await _make_store()
    try:
        session = _make_session()
        handler = _make_handler(session, conversation_store=store)

        ws = _new_ws()
        await handler._handle_conversation_list(ws, {"limit": 200})

        sent = _sent(ws)
        assert sent[0]["type"] == "conversation_list"
    finally:
        await store.close()


async def test_conversation_list_projects_to_documented_shape_only():
    """conversation_list must send only {id, title, updated_at,
    message_count} per item — not the full store row (user_id, created_at,
    metadata, is_archived), matching docs/wiki/websocket-client.md and
    avoiding an unnecessary payload/surface-area leak."""
    store = await _make_store()
    try:
        session = _make_session()
        handler = _make_handler(session, conversation_store=store)
        await store.create_conversation("conv-1", "alice", title="Hello", metadata={"secret": "internal"})

        ws = _new_ws()
        await handler._handle_conversation_list(ws, {})

        sent = _sent(ws)
        assert sent[0]["type"] == "conversation_list"
        item = sent[0]["conversations"][0]
        assert set(item.keys()) == {"id", "title", "updated_at", "message_count"}
        assert item["id"] == "conv-1"
        assert item["title"] == "Hello"
    finally:
        await store.close()


async def test_conversation_list_sends_empty_string_for_untitled_conversation():
    store = await _make_store()
    try:
        session = _make_session()
        handler = _make_handler(session, conversation_store=store)
        await store.create_conversation("conv-1", "alice")

        ws = _new_ws()
        await handler._handle_conversation_list(ws, {})

        assert _sent(ws)[0]["conversations"][0]["title"] == ""
    finally:
        await store.close()


# ---------------------------------------------------------------------------
# conversation_load reads history via aget_state only
# ---------------------------------------------------------------------------


async def test_conversation_load_reads_history_via_aget_state_only():
    store = await _make_store()
    try:
        session = _make_session()
        chat_graph = _make_chat_graph()
        handler = _make_handler(session, conversation_store=store, chat_graph=chat_graph)

        await store.create_conversation("conv-1", "alice", title="Existing")
        chat_graph._checkpoints["conv-1"] = [
            {"role": "user", "content": "hi", "metadata": {"message_id": "m1"}},
            {"role": "assistant", "content": "hello", "metadata": {"message_id": "m2"}},
        ]

        # Spy on the store to prove it's never asked for message content.
        store.get_conversation = AsyncMock(wraps=store.get_conversation)

        ws = _new_ws()
        await handler._handle_conversation_load(ws, {"conversation_id": "conv-1"})

        chat_graph.aget_state.assert_awaited_once_with({"configurable": {"thread_id": "conv-1"}})
        sent = _sent(ws)
        assert sent[0]["type"] == "conversation_loaded"
        assert [m["message_id"] for m in sent[0]["messages"]] == ["m1", "m2"]
        assert session.metadata["conversation_id"] == "conv-1"

        # get_conversation is legitimately called for the ownership check —
        # but nothing on the store is ever asked to return message content
        # (BaseConversationStore has no such method to call in the first
        # place; this assertion documents that aget_state is the sole
        # message source).
        store.get_conversation.assert_awaited_once_with("conv-1")
    finally:
        await store.close()


async def test_conversation_load_returns_empty_history_for_zero_message_conversation():
    """A brand-new conversation with no recorded turns (e.g. created via
    REST POST, never chatted in) has no checkpoint yet — that must load
    successfully with an empty message list, not conversation_history_unavailable."""
    store = await _make_store()
    try:
        session = _make_session()
        handler = _make_handler(session, conversation_store=store)
        await store.create_conversation("conv-1", "alice")  # message_count defaults to 0

        ws = _new_ws()
        await handler._handle_conversation_load(ws, {"conversation_id": "conv-1"})

        sent = _sent(ws)
        assert sent[0]["type"] == "conversation_loaded"
        assert sent[0]["messages"] == []
        assert session.metadata.get("conversation_id") == "conv-1"
    finally:
        await store.close()


async def test_conversation_load_returns_history_unavailable_when_turns_recorded_but_checkpoint_missing():
    """A conversation with recorded turns (message_count > 0) whose
    checkpoint is missing really has lost history (e.g. MemorySaver after a
    restart) — that must return conversation_history_unavailable."""
    store = await _make_store()
    try:
        session = _make_session()
        handler = _make_handler(session, conversation_store=store)
        await store.create_conversation("conv-1", "alice")
        await store.record_turn("conv-1")  # message_count becomes 1, no matching checkpoint exists

        ws = _new_ws()
        await handler._handle_conversation_load(ws, {"conversation_id": "conv-1"})

        sent = _sent(ws)
        assert sent[0]["type"] == "conversation_error"
        assert sent[0]["code"] == "conversation_history_unavailable"
        # Session must not be switched onto a conversation with lost history.
        assert session.metadata.get("conversation_id") is None
    finally:
        await store.close()


# ---------------------------------------------------------------------------
# In-flight turns (XMGPLAT-11977): conversation_loaded.in_progress and
# closing messages for interrupted turns
# ---------------------------------------------------------------------------

_TOOL_CALL = {"id": "tc-1", "name": "get_job", "args": {"job_id": "j1"}}


def _tool_loop_messages():
    return [
        {"role": "user", "content": "validate job", "metadata": {"message_id": "m1"}},
        {"role": "assistant", "content": "", "tool_calls": [_TOOL_CALL], "metadata": {"message_id": "m2"}},
        {
            "role": "tool",
            "content": "[]",
            "tool_results": [{"tool_call_id": "tc-1", "name": "get_job", "result": "{}"}],
            "metadata": {},
        },
    ]


async def test_conversation_load_reports_not_in_progress_for_tool_terminated_history():
    """History ending on a tool message with nothing running must not be
    reported as pending — that was the stuck-banner bug."""
    store = await _make_store()
    try:
        session = _make_session()
        chat_graph = _make_chat_graph()
        handler = _make_handler(session, conversation_store=store, chat_graph=chat_graph)
        await store.create_conversation("conv-1", "alice")
        chat_graph._checkpoints["conv-1"] = _tool_loop_messages()

        ws = _new_ws()
        await handler._handle_conversation_load(ws, {"conversation_id": "conv-1"})

        sent = _sent(ws)
        assert sent[0]["type"] == "conversation_loaded"
        assert sent[0]["in_progress"] is False
    finally:
        await store.close()


async def test_conversation_load_closes_and_persists_a_stuck_tool_loop():
    """A conversation left mid tool-loop by a turn that never closed itself
    (process killed, or stuck before this fix) is repaired on load."""
    store = await _make_store()
    try:
        session = _make_session()
        chat_graph = _make_chat_graph()
        handler = _make_handler(session, conversation_store=store, chat_graph=chat_graph)
        await store.create_conversation("conv-1", "alice")
        chat_graph._checkpoints["conv-1"] = _tool_loop_messages()

        ws = _new_ws()
        await handler._handle_conversation_load(ws, {"conversation_id": "conv-1"})

        closing = _sent(ws)[0]["messages"][-1]
        assert closing["role"] == "assistant"
        assert closing["content"] == websocket_handler._INTERRUPTED_TURN_MESSAGE
        assert closing["metadata"]["interrupted"] is True
        assert chat_graph._checkpoints["conv-1"][-1]["metadata"]["interrupted"] is True

        # Loading again does not stack a second closing message.
        await handler._handle_conversation_load(_new_ws(), {"conversation_id": "conv-1"})
        assert [m["role"] for m in chat_graph._checkpoints["conv-1"]] == ["user", "assistant", "tool", "assistant"]
    finally:
        await store.close()


async def test_conversation_load_reports_in_progress_while_turn_is_running():
    store = await _make_store()
    try:
        session = _make_session()
        chat_graph = _make_chat_graph()
        handler = _make_handler(session, conversation_store=store, chat_graph=chat_graph)
        await store.create_conversation("conv-1", "alice")
        session.metadata["conversation_id"] = "conv-1"

        started = asyncio.Event()
        release = asyncio.Event()

        async def blocking_ainvoke(inputs, config):
            chat_graph._checkpoints["conv-1"] = _tool_loop_messages()
            chat_graph._checkpoints["conv-1"][0]["metadata"]["message_id"] = config["configurable"]["user_message_id"]
            started.set()
            await release.wait()
            msgs = chat_graph._checkpoints["conv-1"]
            msgs.append({"role": "assistant", "content": "done", "metadata": {"message_id": "m4"}})
            return {"messages": msgs, "metadata": {}, "kb_results": []}

        chat_graph.ainvoke = AsyncMock(side_effect=blocking_ainvoke)

        turn = asyncio.create_task(handler._handle_chat_message(_new_ws(), {"message": "validate job"}))
        await started.wait()

        # A second connection (e.g. the user reopened the tab) loads the conversation mid-turn. It is
        # not a signed-in connection the turn's frames are sent to, so it must not be told they follow:
        # it gets what is checkpointed so far and polls.
        ws_during = _new_ws()
        await handler._handle_conversation_load(ws_during, {"conversation_id": "conv-1"})
        assert _sent(ws_during)[0]["in_progress"] is True
        assert _sent(ws_during)[0]["live"] is False
        assert handler.in_progress("conv-1")
        assert len(_sent(ws_during)[0]["messages"]) == len(_tool_loop_messages())
        assert len(_sent(ws_during)) == 1
        # Nor is it replayed the turn when its own message is refused.
        await handler._handle_chat_message(ws_during, {"message": "and another"})
        assert [f["type"] for f in _sent(ws_during)[1:]] == ["typing", "error"]
        # A running turn's tool loop is not mistaken for a stuck one.
        chat_graph.aupdate_state.assert_not_awaited()

        release.set()
        await turn

        ws_after = _new_ws()
        await handler._handle_conversation_load(ws_after, {"conversation_id": "conv-1"})
        assert _sent(ws_after)[0]["in_progress"] is False
        assert not handler.in_progress("conv-1")
        # A completed turn is left untouched — no closing message.
        assert chat_graph._checkpoints["conv-1"][-1]["content"] == "done"
    finally:
        await store.close()


# ---------------------------------------------------------------------------
# Live turn: every tab of the user on the conversation follows a running turn
# ---------------------------------------------------------------------------


class _LiveTurnHarness:
    """A real session manager with several connections, and a turn the test steps through."""

    def __init__(self, store, chat_graph):
        cfg = _make_config(max_sessions=100, session_timeout=3600)
        self.manager = ChatSessionManager(cfg)
        self.graph = chat_graph
        self.handler = WebSocketChatHandler(
            session_manager=self.manager, config=cfg, chat_graph=chat_graph, conversation_store=store
        )
        self.step = asyncio.Event()
        self.resume = asyncio.Event()

    async def connect(self, user_id, conversation_id=None, verified=True):
        """``verified=False`` is a connection that only claims ``user_id`` (the ``?user_id=`` parameter)."""
        ws = _new_ws()
        ws.close = AsyncMock()
        await self.manager.create_session(ws, user_id=user_id, is_authenticated=verified)
        if verified:
            (await self.manager.get_session(ws)).mark_verified()
        if conversation_id is not None:
            (await self.manager.get_session(ws)).metadata["conversation_id"] = conversation_id
        return ws

    def script(self, frames):
        """``ainvoke`` writes the user message, then emits each frame and waits for ``advance``."""

        async def ainvoke(inputs, config):
            msgs = self.graph._checkpoints.setdefault(config["configurable"]["thread_id"], [])
            msgs.append(_user_message(inputs, config))
            on_progress = config["configurable"]["on_progress"]
            for frame in frames:
                await on_progress({**frame, "timestamp": datetime.now().isoformat()})
                self.step.set()
                await self.resume.wait()
                self.resume.clear()
            msgs.append({"role": "assistant", "content": "done", "metadata": {"message_id": "m-done"}})
            return {"messages": msgs, "metadata": {}, "kb_results": []}

        self.graph.ainvoke = AsyncMock(side_effect=ainvoke)

    async def wait_step(self):
        await self.step.wait()
        self.step.clear()

    def advance(self):
        self.resume.set()


def _user_message(inputs, config):
    """The user message as init_turn checkpoints it, with the id the handler gave it."""
    message_id = config["configurable"].get("user_message_id")
    return {"role": "user", "content": inputs["user_message"], "metadata": {"message_id": message_id}}


_TOOL_START = {"type": "tool_call_start", "tool_call_id": "tc-1", "name": "get_job", "arguments": {}}
_CALLING = {"type": "typing", "message": "Calling get_job... (1/1)"}


def _types(ws):
    return [f["type"] for f in _sent(ws)]


async def test_running_turn_reaches_the_users_other_tabs_on_that_conversation_only():
    store = await _make_store()
    harness = _LiveTurnHarness(store, _make_chat_graph())
    try:
        await store.create_conversation("conv-1", "alice")
        origin = await harness.connect("alice", "conv-1")
        watcher = await harness.connect("alice", "conv-1")
        elsewhere = await harness.connect("alice", "conv-2")
        stranger = await harness.connect("bob", "conv-1")
        harness.script([_CALLING, _TOOL_START])

        turn = asyncio.create_task(harness.handler._handle_chat_message(origin, {"message": "validate job"}))
        await harness.wait_step()
        harness.advance()
        await harness.wait_step()
        harness.advance()
        await turn

        assert _types(watcher) == [
            "turn_started",
            "typing",
            "typing",
            "tool_call_start",
            "ai_response",
            "conversation_updated",
        ]
        started, thinking = _sent(watcher)[:2]
        assert started["message"] == "validate job" and started["conversation_id"] == "conv-1"
        assert thinking["message"] == "AI is thinking..."
        assert _sent(watcher)[-2]["message"] == "done"
        # The sender already shows its own message and gets each frame once.
        assert "turn_started" not in _types(origin)
        assert _types(origin).count("ai_response") == 1
        # Another conversation's tab only hears that the list changed.
        assert _types(elsewhere) == ["conversation_updated"]
        assert _sent(stranger) == []
        assert harness.handler._live_turns == {}
    finally:
        await harness.handler.shutdown()
        await store.close()


async def test_tab_opening_a_running_turn_is_caught_up_then_follows_it_live():
    store = await _make_store()
    harness = _LiveTurnHarness(store, _make_chat_graph())
    try:
        await store.create_conversation("conv-1", "alice")
        harness.graph._checkpoints["conv-1"] = [
            {"role": "user", "content": "earlier", "metadata": {}},
            {"role": "assistant", "content": "earlier answer", "tool_calls": [], "metadata": {"message_id": "a1"}},
        ]
        origin = await harness.connect("alice", "conv-1")
        harness.script([_CALLING, _TOOL_START])

        turn = asyncio.create_task(harness.handler._handle_chat_message(origin, {"message": "validate job"}))
        await harness.wait_step()

        late = await harness.connect("alice")
        await harness.handler._handle_conversation_load(late, {"conversation_id": "conv-1"})
        loaded = _sent(late)[0]
        assert loaded["live"] is True and loaded["in_progress"] is True
        assert [m["content"] for m in loaded["messages"]] == ["earlier", "earlier answer"]
        # The thinking notice was replaced by the later typing frame: only the latest status is replayed.
        assert _types(late) == ["conversation_loaded", "turn_started", "typing"]
        assert _sent(late)[2]["message"] == _CALLING["message"]

        harness.advance()
        await harness.wait_step()
        harness.advance()
        await turn

        assert _types(late)[3:] == ["tool_call_start", "ai_response", "conversation_updated"]
    finally:
        await harness.handler.shutdown()
        await store.close()


async def test_tab_opening_an_answered_turn_gets_the_answer_from_history_only():
    store = await _make_store()
    harness = _LiveTurnHarness(store, _make_chat_graph())
    try:
        await store.create_conversation("conv-1", "alice")
        origin = await harness.connect("alice", "conv-1")
        harness.script([])
        await harness.handler._handle_chat_message(origin, {"message": "validate job"})
        assert harness.handler._live_turns == {}

        # Between the graph returning and the ai_response going out, a load sees the answer already.
        answered = websocket_handler._LiveTurn(
            origin=origin, user_id="alice", user_message="validate job", started_at="t", answered=True
        )
        harness.handler._live_turns["conv-1"] = answered
        late = await harness.connect("alice")
        await harness.handler._handle_conversation_load(late, {"conversation_id": "conv-1"})
        assert _sent(late)[0]["live"] is False
        assert _sent(late)[0]["messages"][-1]["content"] == "done"
        # So the ai_response still to come is not sent to it a second time.
        assert harness.handler._turn_viewers(answered, "conv-1") == []
    finally:
        await harness.handler.shutdown()
        await store.close()


async def test_tab_opening_a_turn_whose_answer_is_checkpointed_but_not_sent_gets_it_once():
    store = await _make_store()
    harness = _LiveTurnHarness(store, _make_chat_graph())
    try:
        await store.create_conversation("conv-1", "alice")
        origin = await harness.connect("alice", "conv-1")

        # The answer is checkpointed while later nodes (citation boost, token usage) still run.
        async def ainvoke(inputs, config):
            msgs = harness.graph._checkpoints.setdefault("conv-1", [])
            msgs.append(_user_message(inputs, config))
            msgs.append({"role": "assistant", "content": "done", "tool_calls": [], "metadata": {"message_id": "m"}})
            harness.step.set()
            await harness.resume.wait()
            return {"messages": msgs, "metadata": {}, "kb_results": []}

        harness.graph.ainvoke = AsyncMock(side_effect=ainvoke)
        turn = asyncio.create_task(harness.handler._handle_chat_message(origin, {"message": "validate job"}))
        await harness.wait_step()

        late = await harness.connect("alice")
        await harness.handler._handle_conversation_load(late, {"conversation_id": "conv-1"})
        assert _sent(late)[0]["live"] is True
        assert _sent(late)[0]["messages"] == []

        harness.advance()
        await turn

        assert _types(late) == ["conversation_loaded", "turn_started", "typing", "ai_response", "conversation_updated"]
    finally:
        await harness.handler.shutdown()
        await store.close()


async def test_tab_that_stops_reading_is_closed_instead_of_stalling_the_turn(monkeypatch):
    monkeypatch.setattr(websocket_handler, "_FOLLOWER_SEND_TIMEOUT_SECONDS", 0.01)
    store = await _make_store()
    harness = _LiveTurnHarness(store, _make_chat_graph())
    try:
        await store.create_conversation("conv-1", "alice")
        origin = await harness.connect("alice", "conv-1")
        stalled = await harness.connect("alice", "conv-1")
        never = asyncio.Event()

        async def hang(frame):
            await never.wait()

        stalled.send_json = AsyncMock(side_effect=hang)
        harness.script([_CALLING])

        turn = asyncio.create_task(harness.handler._handle_chat_message(origin, {"message": "validate job"}))
        await harness.wait_step()
        harness.advance()
        await asyncio.wait_for(turn, 1)
        await asyncio.sleep(0)

        assert _types(origin).count("ai_response") == 1
        # Only the first frame waited on it; it is closed so it reconnects and reloads.
        assert stalled.send_json.await_count == 1
        stalled.close.assert_awaited_once_with(code=1013)
    finally:
        await harness.handler.shutdown()
        await store.close()


async def test_second_message_into_a_running_conversation_is_refused():
    store = await _make_store()
    harness = _LiveTurnHarness(store, _make_chat_graph())
    try:
        await store.create_conversation("conv-1", "alice")
        origin = await harness.connect("alice", "conv-1")
        other = await harness.connect("alice", "conv-1")
        harness.script([_CALLING])

        turn = asyncio.create_task(harness.handler._handle_chat_message(origin, {"message": "validate job"}))
        await harness.wait_step()
        await harness.handler._handle_chat_message(other, {"message": "and another"})

        assert _sent(other)[-3]["type"] == "error"
        assert "still running" in _sent(other)[-3]["message"]
        # Replayed: a tab that sent at the same time dropped the turn's start for its own message.
        assert _types(other)[-2:] == ["turn_started", "typing"]
        assert _sent(other)[-2]["message"] == "validate job"
        assert harness.graph.ainvoke.await_count == 1

        harness.advance()
        await turn
        assert _types(other)[-2:] == ["ai_response", "conversation_updated"]
    finally:
        await harness.handler.shutdown()
        await store.close()


def test_before_running_turn_cuts_at_the_running_turns_own_message():
    earlier = {"role": "user", "content": "now", "metadata": {"message_id": "u0"}}
    answered = {"role": "assistant", "content": "ok", "tool_calls": [], "metadata": {}}
    running = {"role": "user", "content": "now", "metadata": {"message_id": "u1"}}
    tool_round = {"role": "assistant", "content": "", "tool_calls": [_TOOL_CALL], "metadata": {}}
    answer = {"role": "assistant", "content": "done", "tool_calls": [], "metadata": {}}

    cut = websocket_handler._before_running_turn
    assert cut([earlier, answered, running, tool_round], "u1") == [earlier, answered]
    # Still cut once the answer is checkpointed, before the turn has finished.
    assert cut([earlier, answered, running, tool_round, answer], "u1") == [earlier, answered]
    # Not checkpointed yet: an earlier message with the same text is not mistaken for it.
    assert cut([earlier, answered], "u1") == [earlier, answered]


# ---------------------------------------------------------------------------
# Conversation list: every tab of the user sees roster changes made in another
# ---------------------------------------------------------------------------


def _frames(ws, frame_type):
    return [f for f in _sent(ws) if f["type"] == frame_type]


async def test_new_conversation_and_its_turns_reach_the_users_other_tabs_without_activating_it():
    store = await _make_store()
    harness = _LiveTurnHarness(store, _make_chat_graph())
    try:
        sender = await harness.connect("alice")
        other_tab = await harness.connect("alice", "conv-old")
        stranger = await harness.connect("bob")
        harness.script([])

        await harness.handler._handle_chat_message(sender, {"message": "hello"})

        created = _frames(sender, "conversation_created")[0]["conversation_id"]
        updates = _frames(other_tab, "conversation_updated")
        # Once when created, once after the turn: the second carries the recorded turn.
        assert [u["conversation"]["id"] for u in updates] == [created, created]
        assert updates[0]["conversation"]["message_count"] == 0
        assert updates[1]["conversation"]["message_count"] > 0
        assert _frames(other_tab, "conversation_created") == []
        assert (await harness.manager.get_session(other_tab)).metadata["conversation_id"] == "conv-old"
        assert _frames(sender, "conversation_updated") == []
        assert _sent(stranger) == []
    finally:
        await harness.handler.shutdown()
        await store.close()


async def test_title_and_rename_reach_every_tab_of_the_user():
    store = await _make_store()
    harness = _LiveTurnHarness(store, _make_chat_graph())
    try:
        await store.create_conversation("conv-1", "alice")
        sender = await harness.connect("alice", "conv-1")
        other_tab = await harness.connect("alice")
        stranger = await harness.connect("bob")
        harness.handler._build_title_llm_client = lambda model_id=None: None

        created_by = websocket_handler._LiveTurn(origin=sender, user_id="alice", user_message="Tune L2", started_at="")
        await harness.handler._generate_and_apply_title(
            sender, "conv-1", [{"role": "user", "content": "Tune L2"}], turn=created_by
        )
        await harness.handler._handle_conversation_rename(sender, {"conversation_id": "conv-1", "title": "Mine"})

        for ws in (sender, other_tab):
            assert [f["type"] for f in _sent(ws)] == ["conversation_titled", "conversation_renamed"]
            assert _sent(ws)[1]["title"] == "Mine"
        assert _sent(stranger) == []
    finally:
        await harness.handler.shutdown()
        await store.close()


async def test_final_usage_reaches_every_tab_of_the_sender_but_no_stranger():
    store = await _make_store()
    harness = _LiveTurnHarness(store, _make_chat_graph())
    try:
        await store.create_conversation("conv-1", "alice")
        sender = await harness.connect("alice", "conv-1")
        other_tab = await harness.connect("alice")
        stranger = await harness.connect("bob")
        harness.handler._build_title_llm_client = lambda model_id=None: None
        ledger = UsageLedger("turn-1")
        ledger.record(
            purpose="chat", model_family="anthropic", model_id="anthropic.m", input_tokens=10, output_tokens=2
        )
        turn_usage = websocket_handler._PendingTurnUsage(
            ledger=ledger,
            session_id="s",
            user_id="alice",
            model_id="anthropic.m",
            chat_config=SimpleNamespace(pricing_table=None, token_usage_enabled=False, token_usage_write_timeout=1.0),
        )

        created_by = websocket_handler._LiveTurn(origin=sender, user_id="alice", user_message="Tune L2", started_at="")
        await harness.handler._generate_and_apply_title(
            sender, "conv-1", [{"role": "user", "content": "Tune L2"}], turn=created_by, turn_usage=turn_usage
        )

        for ws in (sender, other_tab):
            (updated,) = _frames(ws, "usage_updated")
            assert (updated["message_id"], updated["usage"]["input_tokens"], updated["usage"]["final"]) == (
                "turn-1",
                10,
                True,
            )
        assert _sent(stranger) == []
    finally:
        await harness.handler.shutdown()
        await store.close()


@pytest.mark.parametrize("delete", ["one", "bulk", "all"])
async def test_deletes_reach_every_tab_and_detach_those_on_a_deleted_conversation(delete):
    store = await _make_store()
    harness = _LiveTurnHarness(store, _make_chat_graph())
    try:
        for conversation in ("conv-1", "conv-2"):
            await store.create_conversation(conversation, "alice")
        sender = await harness.connect("alice")
        on_deleted = await harness.connect("alice", "conv-1")
        on_kept = await harness.connect("alice", "conv-2")
        stranger = await harness.connect("bob", "conv-1")

        if delete == "one":
            await harness.handler._handle_conversation_delete(sender, {"conversation_id": "conv-1"})
            expected = "conversation_deleted"
        elif delete == "bulk":
            await harness.handler._handle_conversation_delete_bulk(sender, {"conversation_ids": ["conv-1"]})
            expected = "conversation_bulk_deleted"
        else:
            await harness.handler._handle_conversation_delete_all(sender, {})
            expected = "conversation_all_deleted"

        for ws in (sender, on_deleted, on_kept):
            assert [f["type"] for f in _sent(ws)] == [expected]
        assert (await harness.manager.get_session(on_deleted)).metadata["conversation_id"] is None
        kept = (await harness.manager.get_session(on_kept)).metadata["conversation_id"]
        assert kept == (None if delete == "all" else "conv-2")
        if delete == "bulk":
            assert _sent(on_deleted)[0]["active_conversation_deleted"] is True
            assert _sent(on_kept)[0]["active_conversation_deleted"] is False
            # Only the copies for other tabs are marked, so a tab can tell them from its own reply.
            assert "from_other_connection" not in _sent(sender)[0]
            assert _sent(on_deleted)[0]["from_other_connection"] is True
        assert _sent(stranger) == []
        assert (await harness.manager.get_session(stranger)).metadata["conversation_id"] == "conv-1"
    finally:
        await harness.handler.shutdown()
        await store.close()


@pytest.mark.parametrize("delete", ["one", "bulk", "all"])
async def test_delete_arriving_during_a_load_never_leaves_that_tab_on_the_deleted_conversation(delete):
    store = await _make_store()
    harness = _LiveTurnHarness(store, _make_chat_graph())
    try:
        await store.create_conversation("conv-1", "alice")
        loading = await harness.connect("alice")
        deleting = await harness.connect("alice")
        reading, resume = asyncio.Event(), asyncio.Event()
        read_checkpoint = harness.graph.aget_state.side_effect

        async def slow_aget_state(cfg):
            reading.set()
            await resume.wait()
            return await read_checkpoint(cfg)

        harness.graph.aget_state.side_effect = slow_aget_state
        load = asyncio.create_task(harness.handler._handle_conversation_load(loading, {"conversation_id": "conv-1"}))
        await reading.wait()

        if delete == "one":
            removal = harness.handler._handle_conversation_delete(deleting, {"conversation_id": "conv-1"})
        elif delete == "bulk":
            removal = harness.handler._handle_conversation_delete_bulk(deleting, {"conversation_ids": ["conv-1"]})
        else:
            removal = harness.handler._handle_conversation_delete_all(deleting, {})
        removal = asyncio.create_task(removal)
        # Unserialised, the delete would finish here while the load still awaits the checkpoint.
        await asyncio.wait({removal}, timeout=0.05)
        resume.set()
        await asyncio.wait_for(asyncio.gather(load, removal), 1)

        # The load finished first, so the delete that followed detached it.
        assert _types(loading)[0] == "conversation_loaded"
        assert (await harness.manager.get_session(loading)).metadata["conversation_id"] is None
    finally:
        await harness.handler.shutdown()
        await store.close()


async def test_load_to_a_tab_that_stops_reading_releases_the_conversation(monkeypatch):
    monkeypatch.setattr(websocket_handler, "_OWN_SEND_TIMEOUT_SECONDS", 0.01)
    store = await _make_store()
    harness = _LiveTurnHarness(store, _make_chat_graph())
    try:
        await store.create_conversation("conv-1", "alice")
        origin = await harness.connect("alice", "conv-1")
        harness.script([_CALLING])
        turn = asyncio.create_task(harness.handler._handle_chat_message(origin, {"message": "validate job"}))
        await harness.wait_step()

        stalled = await harness.connect("alice")
        never = asyncio.Event()

        async def hang(frame):
            await never.wait()

        stalled.send_json = AsyncMock(side_effect=hang)
        await asyncio.wait_for(harness.handler._handle_conversation_load(stalled, {"conversation_id": "conv-1"}), 1)
        harness.advance()
        await asyncio.wait_for(turn, 1)
        await asyncio.sleep(0)

        assert _types(origin).count("ai_response") == 1
        # The replay after the history was never attempted, and the tab is closed so it reloads.
        assert stalled.send_json.await_count == 1
        stalled.close.assert_awaited_once_with(code=1013)
    finally:
        await harness.handler.shutdown()
        await store.close()


async def test_signed_out_tab_stops_getting_the_users_broadcasts():
    store = await _make_store()
    harness = _LiveTurnHarness(store, _make_chat_graph())
    try:
        await store.create_conversation("conv-1", "alice")
        sender = await harness.connect("alice", "conv-1")
        signed_out = await harness.connect("alice", "conv-1")
        await harness.handler._handle_logout(signed_out, {})
        assert _types(signed_out) == ["logout_success"]
        harness.script([])

        await harness.handler._handle_chat_message(sender, {"message": "hello"})
        await harness.handler._handle_conversation_rename(sender, {"conversation_id": "conv-1", "title": "Mine"})
        await harness.handler._handle_conversation_delete(sender, {"conversation_id": "conv-1"})

        assert _types(signed_out) == ["logout_success"]
    finally:
        await harness.handler.shutdown()
        await store.close()


async def test_tab_that_signs_out_between_two_of_its_frames_gets_no_more_of_them():
    store = await _make_store()
    harness = _LiveTurnHarness(store, _make_chat_graph())
    try:
        tab = await harness.connect("alice", "conv-1")

        # The recipient was chosen before the first send; it signs out while that send is awaited.
        async def sign_out(frame):
            (await harness.manager.get_session(tab)).credentials = None

        tab.send_json = AsyncMock(side_effect=sign_out)
        await harness.handler._send_to_viewers([tab], [{"type": "first"}, {"type": "second"}], user_id="alice")

        assert _types(tab) == ["first"]
    finally:
        await harness.handler.shutdown()
        await store.close()


async def test_origin_that_reloaded_the_answered_turn_is_not_sent_the_answer_again():
    store = await _make_store()
    harness = _LiveTurnHarness(store, _make_chat_graph())
    try:
        await store.create_conversation("conv-1", "alice")
        origin = await harness.connect("alice", "conv-1")
        answered = websocket_handler._LiveTurn(
            origin=origin, user_id="alice", user_message="validate job", started_at="t", answered=True
        )
        harness.handler._live_turns["conv-1"] = answered
        harness.graph._checkpoints["conv-1"] = [
            {"role": "user", "content": "validate job", "metadata": {"message_id": answered.user_message_id}},
            {"role": "assistant", "content": "done", "tool_calls": [], "metadata": {"message_id": "m"}},
        ]

        await harness.handler._handle_conversation_load(origin, {"conversation_id": "conv-1"})
        assert _sent(origin)[0]["messages"][-1]["content"] == "done"
        await harness.handler._send_turn_frame(
            origin, "conv-1", {"type": "ai_response", "message": "done"}, answered, finish=True
        )

        assert _types(origin) == ["conversation_loaded"]
        assert harness.handler._live_turns == {}
    finally:
        await harness.handler.shutdown()
        await store.close()


async def test_request_that_fails_before_starting_never_enters_another_tabs_running_turn():
    store = await _make_store()
    harness = _LiveTurnHarness(store, _make_chat_graph())
    try:
        await store.create_conversation("conv-1", "alice")
        origin = await harness.connect("alice", "conv-1")
        watcher = await harness.connect("alice", "conv-1")
        failing = await harness.connect("alice", "conv-1")
        harness.script([_CALLING])
        turn = asyncio.create_task(harness.handler._handle_chat_message(origin, {"message": "validate job"}))
        await harness.wait_step()
        running = harness.handler._live_turns["conv-1"]
        frames_so_far = list(running.frames)

        harness.manager.artifact_store.activate = MagicMock(side_effect=ArtifactError("store is full"))
        await harness.handler._handle_chat_message(failing, {"message": "and another"})

        # Its failure is its own: the running turn neither records it nor shows it to its followers.
        assert _sent(failing)[-1]["type"] == "ai_response" and _sent(failing)[-1]["error"] is True
        assert harness.handler._live_turns["conv-1"] is running
        assert running.frames == frames_so_far
        assert "ai_response" not in _types(watcher) + _types(origin)

        harness.advance()
        await turn
        assert _sent(watcher)[-2]["message"] == "done"
    finally:
        await harness.handler.shutdown()
        await store.close()


async def test_sender_that_stops_reading_is_closed_instead_of_holding_the_conversation(monkeypatch):
    monkeypatch.setattr(websocket_handler, "_OWN_SEND_TIMEOUT_SECONDS", 0.01)
    store = await _make_store()
    harness = _LiveTurnHarness(store, _make_chat_graph())
    try:
        await store.create_conversation("conv-1", "alice")
        origin = await harness.connect("alice", "conv-1")
        watcher = await harness.connect("alice", "conv-1")
        never = asyncio.Event()
        harness.script([])

        async def hang_on_the_answer(frame):
            if frame["type"] == "ai_response":
                await never.wait()

        origin.send_json = AsyncMock(side_effect=hang_on_the_answer)
        await asyncio.wait_for(harness.handler._handle_chat_message(origin, {"message": "validate job"}), 1)
        await asyncio.sleep(0)

        # The follower has the answer, the turn is recorded, and the conversation is free again.
        assert _types(watcher)[-2:] == ["ai_response", "conversation_updated"]
        assert harness.handler._live_turns == {}
        assert not harness.handler._thread_lock("conv-1").locked()
        origin.close.assert_awaited_once_with(code=1013)
    finally:
        await harness.handler.shutdown()
        await store.close()


@pytest.mark.parametrize("change", ["delete", "bulk", "all", "rename"])
async def test_other_tabs_hear_of_a_change_even_when_the_tab_that_made_it_is_gone(change):
    store = await _make_store()
    harness = _LiveTurnHarness(store, _make_chat_graph())
    try:
        await store.create_conversation("conv-1", "alice")
        sender = await harness.connect("alice")
        other_tab = await harness.connect("alice", "conv-1")
        sender.send_json = AsyncMock(side_effect=RuntimeError("socket closed"))
        requests = {
            "delete": (harness.handler._handle_conversation_delete, {"conversation_id": "conv-1"}),
            "bulk": (harness.handler._handle_conversation_delete_bulk, {"conversation_ids": ["conv-1"]}),
            "all": (harness.handler._handle_conversation_delete_all, {}),
            "rename": (harness.handler._handle_conversation_rename, {"conversation_id": "conv-1", "title": "Mine"}),
        }
        handle, data = requests[change]

        with pytest.raises(websocket_handler.WebSocketError):
            await handle(sender, data)

        assert len(_sent(other_tab)) == 1
    finally:
        await harness.handler.shutdown()
        await store.close()


async def test_summary_of_a_conversation_deleted_meanwhile_is_not_announced():
    store = await _make_store()
    harness = _LiveTurnHarness(store, _make_chat_graph())
    try:
        await store.create_conversation("conv-1", "alice")
        sender = await harness.connect("alice", "conv-1")
        other_tab = await harness.connect("alice")

        # A delete holds the user's lock: the update waits for it rather than reading a summary first.
        lock = harness.handler._user_lock("alice")
        await lock.acquire()
        read = store.get_conversation = AsyncMock(side_effect=store.get_conversation)
        announce = asyncio.create_task(harness.handler._announce_conversation_update(sender, "alice", "conv-1"))
        await asyncio.sleep(0)
        assert read.await_count == 0
        await store.delete_conversation("conv-1")
        lock.release()
        await announce

        assert _sent(other_tab) == []
    finally:
        await harness.handler.shutdown()
        await store.close()


async def test_list_read_before_a_delete_never_reaches_the_tab_after_its_notice():
    store = await _make_store()
    harness = _LiveTurnHarness(store, _make_chat_graph())
    try:
        await store.create_conversation("conv-1", "alice")
        listing = await harness.connect("alice")

        lock = harness.handler._user_lock("alice")
        await lock.acquire()
        listed = asyncio.create_task(harness.handler._handle_conversation_list(listing, {}))
        await asyncio.sleep(0)
        await store.delete_conversation("conv-1")
        lock.release()
        await listed

        assert _sent(listing)[0]["conversations"] == []
    finally:
        await harness.handler.shutdown()
        await store.close()


def _signal_next_user_lock(handler):
    """An event set when ``handler`` next reaches for a user's lock; the caller is queued on it by then."""
    reached = asyncio.Event()
    user_lock = handler._user_lock

    def spy(user_id):
        reached.set()
        return user_lock(user_id)

    handler._user_lock = spy
    return reached


async def test_conversation_created_during_a_delete_all_survives_it_and_stays_attached():
    store = await _make_store()
    harness = _LiveTurnHarness(store, _make_chat_graph())
    try:
        sender = await harness.connect("alice")
        deleting = await harness.connect("alice")
        deleting_all, release = asyncio.Event(), asyncio.Event()
        delete_all = store.delete_all_conversations

        async def slow_delete_all(user_id):
            deleting_all.set()
            await release.wait()
            return await delete_all(user_id)

        store.delete_all_conversations = slow_delete_all
        removal = asyncio.create_task(harness.handler._handle_conversation_delete_all(deleting, {}))
        await deleting_all.wait()
        queued = _signal_next_user_lock(harness.handler)
        turn = asyncio.create_task(harness.handler._handle_chat_message(sender, {"message": "hello"}))
        await queued.wait()
        assert await store.get_conversation_count("alice") == 0
        release.set()
        await asyncio.wait_for(asyncio.gather(removal, turn), 1)

        created = _frames(sender, "conversation_created")[0]["conversation_id"]
        assert await store.get_conversation(created) is not None
        assert (await harness.manager.get_session(sender)).metadata["conversation_id"] == created
        # Each tab hears of the delete-all before the conversation created after it.
        assert _types(sender)[:3] == ["typing", "conversation_all_deleted", "conversation_created"]
        assert _types(deleting)[:2] == ["conversation_all_deleted", "conversation_updated"]
        assert _frames(deleting, "conversation_updated")[0]["conversation"]["id"] == created
    finally:
        await harness.handler.shutdown()
        await store.close()


async def test_conversation_created_before_a_delete_all_is_removed_by_it_and_its_tab_detached():
    store = await _make_store()
    harness = _LiveTurnHarness(store, _make_chat_graph())
    try:
        sender = await harness.connect("alice")
        deleting = await harness.connect("alice")
        created, release = asyncio.Event(), asyncio.Event()
        create = store.create_conversation

        async def slow_create(conversation_id, user_id):
            await create(conversation_id, user_id)
            created.set()
            await release.wait()

        store.create_conversation = slow_create
        turn = asyncio.create_task(harness.handler._handle_chat_message(sender, {"message": "hello"}))
        await created.wait()
        queued = _signal_next_user_lock(harness.handler)
        removal = asyncio.create_task(harness.handler._handle_conversation_delete_all(deleting, {}))
        await queued.wait()
        release.set()
        await asyncio.wait_for(asyncio.gather(turn, removal), 1)

        assert await store.get_conversation_count("alice") == 0
        assert (await harness.manager.get_session(sender)).metadata["conversation_id"] is None
        # Each tab hears of the conversation before the delete-all that removed it.
        assert _types(sender).index("conversation_created") < _types(sender).index("conversation_all_deleted")
        assert _types(deleting).index("conversation_updated") < _types(deleting).index("conversation_all_deleted")
    finally:
        await harness.handler.shutdown()
        await store.close()


@pytest.mark.parametrize("request_type", ["load", "delete"])
async def test_error_reply_to_a_tab_that_stops_reading_releases_the_users_lock(monkeypatch, request_type):
    monkeypatch.setattr(websocket_handler, "_OWN_SEND_TIMEOUT_SECONDS", 0.01)
    store = await _make_store()
    harness = _LiveTurnHarness(store, _make_chat_graph())
    try:
        stalled = await harness.connect("alice")
        never = asyncio.Event()

        async def hang(frame):
            await never.wait()

        stalled.send_json = AsyncMock(side_effect=hang)
        handle = {
            "load": harness.handler._handle_conversation_load,
            "delete": harness.handler._handle_conversation_delete,
        }[request_type]

        with pytest.raises(websocket_handler.WebSocketError):
            await asyncio.wait_for(handle(stalled, {"conversation_id": "missing"}), 1)
        await asyncio.sleep(0)

        assert not harness.handler._user_lock("alice").locked()
        stalled.close.assert_awaited_once_with(code=1013)
    finally:
        await harness.handler.shutdown()
        await store.close()


async def test_tab_whose_sso_session_ended_elsewhere_is_told_to_sign_in_instead_of_getting_broadcasts():
    from autolangchat.auth_handler import AuthType, Credentials
    from autolangchat.sso.sso_session_store import SSOSessionStore

    store = await _make_store()
    harness = _LiveTurnHarness(store, _make_chat_graph())
    sso_store = SSOSessionStore()
    harness.handler.sso_session_store = sso_store
    harness.handler.config.sso_session_secret = "s3cr3t-session-secret"
    try:
        await store.create_conversation("conv-1", "alice")
        tabs = {}
        for name in ("sender", "ended", "live"):
            tabs[name] = await harness.connect("alice", "conv-1")
            sso_session_id = sso_store.create_session({"access_token": f"{name}-token"})
            token = sso_store.generate_session_token(sso_session_id, "s3cr3t-session-secret")
            session = await harness.manager.get_session(tabs[name])
            session.credentials = Credentials(auth_type=AuthType.SSO, session_token=token)
            session.mark_verified()
            if name == "ended":
                # Logged out in another tab sharing it, or expired: this socket still holds its credentials.
                sso_store.delete_session(sso_session_id)

        await harness.handler._handle_conversation_rename(
            tabs["sender"], {"conversation_id": "conv-1", "title": "Mine"}
        )
        await asyncio.gather(*harness.handler._background_tasks)

        assert _types(tabs["ended"]) == ["auth_expired"]
        assert (await harness.manager.get_session(tabs["ended"])).credentials is None
        assert _types(tabs["live"]) == ["conversation_renamed"]
    finally:
        await harness.handler.shutdown()
        await store.close()


@pytest.mark.parametrize("request_type", ["delete", "delete_bulk", "delete_all"])
async def test_tab_whose_sso_session_ended_elsewhere_is_still_detached_from_a_deleted_conversation(request_type):
    from autolangchat.auth_handler import AuthType, Credentials
    from autolangchat.sso.sso_session_store import SSOSessionStore

    store = await _make_store()
    harness = _LiveTurnHarness(store, _make_chat_graph())
    sso_store = SSOSessionStore()
    harness.handler.sso_session_store = sso_store
    harness.handler.config.sso_session_secret = "s3cr3t-session-secret"
    try:
        await store.create_conversation("conv-1", "alice")
        deleting = await harness.connect("alice")
        ended = await harness.connect("alice", "conv-1")
        sso_session_id = sso_store.create_session({"access_token": "ended-token"})
        token = sso_store.generate_session_token(sso_session_id, "s3cr3t-session-secret")
        ended_session = await harness.manager.get_session(ended)
        ended_session.credentials = Credentials(auth_type=AuthType.SSO, session_token=token)
        ended_session.mark_verified()
        # Signing in again on this socket keeps its conversation, so a stale one would take its next chat.
        sso_store.delete_session(sso_session_id)

        handle, data = {
            "delete": (harness.handler._handle_conversation_delete, {"conversation_id": "conv-1"}),
            "delete_bulk": (harness.handler._handle_conversation_delete_bulk, {"conversation_ids": ["conv-1"]}),
            "delete_all": (harness.handler._handle_conversation_delete_all, {}),
        }[request_type]
        await handle(deleting, data)
        await asyncio.gather(*harness.handler._background_tasks)

        assert ended_session.metadata["conversation_id"] is None
        assert _types(ended) == ["auth_expired"]
    finally:
        await harness.handler.shutdown()
        await store.close()


async def test_follower_whose_sso_session_ends_mid_turn_is_told_to_sign_in_instead_of_waiting():
    from autolangchat.auth_handler import AuthType, Credentials
    from autolangchat.sso.sso_session_store import SSOSessionStore

    store = await _make_store()
    harness = _LiveTurnHarness(store, _make_chat_graph())
    sso_store = SSOSessionStore()
    harness.handler.sso_session_store = sso_store
    harness.handler.config.sso_session_secret = "s3cr3t-session-secret"
    try:
        await store.create_conversation("conv-1", "alice")
        origin = await harness.connect("alice", "conv-1")
        follower = await harness.connect("alice", "conv-1")
        sso_session_id = sso_store.create_session({"access_token": "follower-token"})
        token = sso_store.generate_session_token(sso_session_id, "s3cr3t-session-secret")
        follower_session = await harness.manager.get_session(follower)
        follower_session.credentials = Credentials(auth_type=AuthType.SSO, session_token=token)
        follower_session.mark_verified()
        harness.script([_CALLING])

        turn = asyncio.create_task(harness.handler._handle_chat_message(origin, {"message": "validate job"}))
        await harness.wait_step()
        sso_store.delete_session(sso_session_id)
        harness.advance()
        await asyncio.wait_for(turn, 1)
        await asyncio.gather(*harness.handler._background_tasks)

        # It never gets the answer, so it must hear why rather than keep waiting for it.
        assert _types(follower) == ["turn_started", "typing", "typing", "auth_expired"]
        assert follower_session.credentials is None
        assert _types(origin).count("ai_response") == 1
    finally:
        await harness.handler.shutdown()
        await store.close()


@pytest.mark.parametrize("change", ["create", "turn", "rename", "delete", "bulk", "all"])
async def test_connection_that_only_claims_a_user_id_changes_nothing_for_that_users_tabs(change):
    store = await _make_store()
    harness = _LiveTurnHarness(store, _make_chat_graph())
    harness.handler._build_title_llm_client = lambda model_id=None: None
    try:
        await store.create_conversation("conv-1", "alice")
        # Anyone can open a socket with ``?user_id=alice``; nothing verified that it is alice.
        claimed = await harness.connect("alice", None if change == "create" else "conv-1", verified=False)
        alices_tab = await harness.connect("alice", "conv-1")
        harness.script([])
        handle, data = {
            "create": (harness.handler._handle_chat_message, {"message": "hello"}),
            "turn": (harness.handler._handle_chat_message, {"message": "hello"}),
            "rename": (harness.handler._handle_conversation_rename, {"conversation_id": "conv-1", "title": "Mine"}),
            "delete": (harness.handler._handle_conversation_delete, {"conversation_id": "conv-1"}),
            "bulk": (harness.handler._handle_conversation_delete_bulk, {"conversation_ids": ["conv-1"]}),
            "all": (harness.handler._handle_conversation_delete_all, {}),
        }[change]

        await handle(claimed, data)
        await asyncio.gather(*harness.handler._background_tasks)

        # No list change, no turn frame and no detach reaches the verified tab.
        assert _sent(alices_tab) == []
        assert (await harness.manager.get_session(alices_tab)).metadata["conversation_id"] == "conv-1"
        # The claiming connection is still answered itself, as before.
        expected = {
            "create": "conversation_titled",
            "turn": "ai_response",
            "rename": "conversation_renamed",
            "delete": "conversation_deleted",
            "bulk": "conversation_bulk_deleted",
            "all": "conversation_all_deleted",
        }[change]
        assert expected in _types(claimed)
    finally:
        await harness.handler.shutdown()
        await store.close()


def _sso_handler(harness, user_id):
    """Give ``harness`` an SSO store; returns it with a session token that verifies as ``user_id``."""
    from autolangchat.sso.sso_session_store import SSOSessionStore

    sso_store = SSOSessionStore()
    harness.handler.sso_session_store = sso_store
    harness.handler.config.sso_session_secret = "s3cr3t-session-secret"
    harness.handler.config.auth_verification_endpoint = None
    sso_session_id = sso_store.create_session({"access_token": "token"}, user_info={"email": user_id})
    return sso_store, sso_store.generate_session_token(sso_session_id, "s3cr3t-session-secret")


async def test_sso_sign_in_after_connecting_verifies_a_connection_that_claimed_the_same_user_id():
    store = await _make_store()
    harness = _LiveTurnHarness(store, _make_chat_graph())
    _, token = _sso_handler(harness, "alice")
    try:
        await store.create_conversation("conv-1", "alice")
        late = await harness.connect("alice", "conv-1", verified=False)
        sender = await harness.connect("alice", "conv-1")

        await harness.handler._handle_conversation_rename(sender, {"conversation_id": "conv-1", "title": "Before"})
        assert _sent(late) == []

        await harness.handler._handle_auth_message(late, {"auth_type": "sso", "session_token": token})
        session = await harness.manager.get_session(late)
        assert session.is_authenticated and session.user_id == "alice"
        # The same user: what it had open stays open.
        assert session.metadata["conversation_id"] == "conv-1"

        await harness.handler._handle_conversation_rename(sender, {"conversation_id": "conv-1", "title": "After"})
        assert _types(late) == ["auth_configured", "conversation_renamed"]
        # And its own changes now reach the user's other tabs.
        await harness.handler._handle_conversation_rename(late, {"conversation_id": "conv-1", "title": "Mine"})
        assert _sent(sender)[-1]["title"] == "Mine"
    finally:
        await harness.handler.shutdown()
        await store.close()


async def test_sso_sign_in_as_another_user_than_the_one_claimed_takes_the_verified_identity():
    store = await _make_store()
    harness = _LiveTurnHarness(store, _make_chat_graph())
    _, token = _sso_handler(harness, "bob")
    try:
        await store.create_conversation("conv-1", "alice")
        await store.create_conversation("conv-2", "bob")
        late = await harness.connect("alice", "conv-1", verified=False)
        alices_tab = await harness.connect("alice", "conv-1")
        bobs_tab = await harness.connect("bob", "conv-2")

        await harness.handler._handle_auth_message(late, {"auth_type": "sso", "session_token": token})

        session = await harness.manager.get_session(late)
        assert session.is_authenticated and session.user_id == "bob"
        # Alice's conversation is not Bob's to keep open.
        assert session.metadata["conversation_id"] is None
        assert late not in [s.websocket for s in harness.manager.connections_for_user("alice")]

        await harness.handler._handle_conversation_rename(alices_tab, {"conversation_id": "conv-1", "title": "A"})
        await harness.handler._handle_conversation_rename(bobs_tab, {"conversation_id": "conv-2", "title": "B"})
        assert [f["conversation_id"] for f in _frames(late, "conversation_renamed")] == ["conv-2"]
    finally:
        await harness.handler.shutdown()
        await store.close()


async def test_other_tabs_hear_of_a_new_conversation_even_when_the_tab_that_created_it_is_gone():
    store = await _make_store()
    harness = _LiveTurnHarness(store, _make_chat_graph())
    try:
        sender = await harness.connect("alice")
        other_tab = await harness.connect("alice", "conv-old")

        async def gone_before_the_acknowledgement(frame):
            if frame["type"] == "conversation_created":
                raise RuntimeError("socket closed")

        sender.send_json = AsyncMock(side_effect=gone_before_the_acknowledgement)
        await harness.handler._handle_chat_message(sender, {"message": "hello"})

        # The row is committed by then, so the list of every other tab has to show it.
        (created,) = await store.list_conversations("alice")
        assert [f["conversation"]["id"] for f in _frames(other_tab, "conversation_updated")] == [created["id"]]
    finally:
        await harness.handler.shutdown()
        await store.close()


@pytest.mark.parametrize("change", ["turn", "rename", "delete", "bulk", "all"])
async def test_tabs_are_sent_to_at_the_same_time_so_slow_ones_do_not_add_up(monkeypatch, change):
    monkeypatch.setattr(websocket_handler, "_FOLLOWER_SEND_TIMEOUT_SECONDS", 0.2)
    store = await _make_store()
    harness = _LiveTurnHarness(store, _make_chat_graph())
    try:
        await store.create_conversation("conv-1", "alice")
        sender = await harness.connect("alice", "conv-1")
        slow_tabs = [await harness.connect("alice", "conv-1") for _ in range(3)]
        healthy = await harness.connect("alice", "conv-1")
        reached_healthy = asyncio.Event()

        # Each slow tab takes its frame only once the tab listed after all of them has had it:
        # sent to one at a time, they would time out and be closed first.
        async def accept_after_healthy(frame):
            await reached_healthy.wait()

        async def accept(frame):
            reached_healthy.set()

        for tab in slow_tabs:
            tab.send_json = AsyncMock(side_effect=accept_after_healthy)
        healthy.send_json = AsyncMock(side_effect=accept)
        harness.script([])
        handle, data = {
            "turn": (harness.handler._handle_chat_message, {"message": "hello"}),
            "rename": (harness.handler._handle_conversation_rename, {"conversation_id": "conv-1", "title": "Mine"}),
            "delete": (harness.handler._handle_conversation_delete, {"conversation_id": "conv-1"}),
            "bulk": (harness.handler._handle_conversation_delete_bulk, {"conversation_ids": ["conv-1"]}),
            "all": (harness.handler._handle_conversation_delete_all, {}),
        }[change]

        await asyncio.wait_for(handle(sender, data), 2)
        await asyncio.sleep(0)

        assert _types(healthy) != []
        for tab in slow_tabs:
            assert _types(tab) == _types(healthy)
            tab.close.assert_not_awaited()
        if change == "bulk":
            # Each tab still gets its own copy, saying whether the conversation it had open went.
            assert all(_sent(tab)[0]["active_conversation_deleted"] is True for tab in slow_tabs)
    finally:
        await harness.handler.shutdown()
        await store.close()


@pytest.mark.parametrize("request_type", ["delete", "delete_bulk", "delete_all"])
async def test_tab_that_logged_out_is_still_detached_from_a_deleted_conversation(request_type):
    store = await _make_store()
    harness = _LiveTurnHarness(store, _make_chat_graph())
    try:
        await store.create_conversation("conv-1", "alice")
        deleting = await harness.connect("alice")
        logged_out = await harness.connect("alice", "conv-1")
        await harness.handler._handle_logout(logged_out, {})
        handle, data = {
            "delete": (harness.handler._handle_conversation_delete, {"conversation_id": "conv-1"}),
            "delete_bulk": (harness.handler._handle_conversation_delete_bulk, {"conversation_ids": ["conv-1"]}),
            "delete_all": (harness.handler._handle_conversation_delete_all, {}),
        }[request_type]

        await handle(deleting, data)

        # Signing in again on this socket keeps what it has open, and its next chat must not go
        # to the deleted conversation. Signed out, it is told nothing.
        assert (await harness.manager.get_session(logged_out)).metadata["conversation_id"] is None
        assert _types(logged_out) == ["logout_success"]
    finally:
        await harness.handler.shutdown()
        await store.close()


@pytest.mark.parametrize("change", ["rename", "delete", "bulk", "all"])
async def test_acknowledgement_reaches_its_tab_before_a_later_change_from_another_tab(change):
    store = await _make_store()
    harness = _LiveTurnHarness(store, _make_chat_graph())
    try:
        await store.create_conversation("conv-1", "alice")
        await store.create_conversation("conv-2", "alice")
        sender = await harness.connect("alice")
        other_tab = await harness.connect("alice")
        delivered = []
        acknowledging, release = asyncio.Event(), asyncio.Event()

        # The first frame the sender is sent is its acknowledgement; it takes a while to go out.
        async def deliver(frame):
            if not acknowledging.is_set():
                acknowledging.set()
                await release.wait()
            delivered.append(frame["type"])

        sender.send_json = AsyncMock(side_effect=deliver)
        handle, data, acknowledgement = {
            "rename": (
                harness.handler._handle_conversation_rename,
                {"conversation_id": "conv-1", "title": "Mine"},
                "conversation_renamed",
            ),
            "delete": (
                harness.handler._handle_conversation_delete,
                {"conversation_id": "conv-2"},
                "conversation_deleted",
            ),
            "bulk": (
                harness.handler._handle_conversation_delete_bulk,
                {"conversation_ids": ["conv-2"]},
                "conversation_bulk_deleted",
            ),
            "all": (harness.handler._handle_conversation_delete_all, {}, "conversation_all_deleted"),
        }[change]
        first = asyncio.create_task(handle(sender, data))
        await acknowledging.wait()

        # A rename put back after the delete's notice would list the conversation again; a
        # delete-all acknowledged late would clear the conversation created since.
        if change == "all":
            later = harness.handler._handle_chat_message(other_tab, {"message": "hello"})
            notice = "conversation_updated"
        else:
            later = harness.handler._handle_conversation_delete(other_tab, {"conversation_id": "conv-1"})
            notice = "conversation_deleted"
        later = asyncio.create_task(later)
        await asyncio.wait({later}, timeout=0.05)
        release.set()
        await asyncio.wait_for(asyncio.gather(first, later), 1)

        assert delivered[:2] == [acknowledgement, notice]
    finally:
        await harness.handler.shutdown()
        await store.close()


async def test_unverified_credentials_installed_after_a_logout_do_not_sign_the_connection_back_in():
    store = await _make_store()
    harness = _LiveTurnHarness(store, _make_chat_graph())
    harness.handler.config.auth_verification_endpoint = None
    try:
        await store.create_conversation("conv-1", "alice")
        sender = await harness.connect("alice", "conv-1")
        tab = await harness.connect("alice", "conv-1")
        await harness.handler._handle_logout(tab, {})
        # Nothing verifies this key: any non-empty one is accepted as credentials for tool calls.
        await harness.handler._handle_auth_message(tab, {"auth_type": "api_key", "api_key": "anything"})
        assert _types(tab) == ["logout_success", "auth_configured"]
        harness.script([])

        await harness.handler._handle_chat_message(sender, {"message": "private"})
        await harness.handler._handle_conversation_rename(sender, {"conversation_id": "conv-1", "title": "Mine"})

        assert _types(tab) == ["logout_success", "auth_configured"]
        assert not (await harness.manager.get_session(tab)).signed_in
    finally:
        await harness.handler.shutdown()
        await store.close()


async def test_unverified_credentials_replacing_verified_ones_sign_the_connection_out():
    store = await _make_store()
    harness = _LiveTurnHarness(store, _make_chat_graph())
    harness.handler.config.auth_verification_endpoint = None
    try:
        await store.create_conversation("conv-1", "alice")
        sender = await harness.connect("alice", "conv-1")
        tab = await harness.connect("alice", "conv-1")

        await harness.handler._handle_auth_message(tab, {"auth_type": "api_key", "api_key": "anything"})
        await harness.handler._handle_conversation_rename(sender, {"conversation_id": "conv-1", "title": "Mine"})

        assert _types(tab) == ["auth_configured"]
    finally:
        await harness.handler.shutdown()
        await store.close()


@pytest.mark.parametrize("vouched_for", ["alice", "bob"])
async def test_replacement_credentials_keep_the_connection_signed_in_only_if_verified_as_the_same_user(vouched_for):
    store = await _make_store()
    harness = _LiveTurnHarness(store, _make_chat_graph())
    harness.handler.config.auth_verification_endpoint = "https://app.example/verify"
    try:
        await store.create_conversation("conv-1", "alice")
        sender = await harness.connect("alice", "conv-1")
        tab = await harness.connect("alice", "conv-1")
        verify = AsyncMock(return_value=(True, "ok", {"user_id": vouched_for}))
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(websocket_handler.AuthenticationHandler, "verify_credentials_remote", verify)
            await harness.handler._handle_auth_message(tab, {"auth_type": "bearer_token", "token": "t"})

        await harness.handler._handle_conversation_rename(sender, {"conversation_id": "conv-1", "title": "Mine"})

        expected = ["auth_configured", "conversation_renamed"] if vouched_for == "alice" else ["auth_configured"]
        assert _types(tab) == expected
    finally:
        await harness.handler.shutdown()
        await store.close()


@pytest.mark.parametrize("change", ["switch_user", "logout"])
async def test_origin_that_stops_being_the_sender_mid_turn_gets_no_more_of_it_while_followers_do(change):
    store = await _make_store()
    harness = _LiveTurnHarness(store, _make_chat_graph())
    _, bobs_token = _sso_handler(harness, "bob")
    try:
        await store.create_conversation("conv-1", "alice")
        origin = await harness.connect("alice", "conv-1")
        follower = await harness.connect("alice", "conv-1")
        harness.script([_CALLING, _TOOL_START])

        turn = asyncio.create_task(harness.handler._handle_chat_message(origin, {"message": "validate job"}))
        await harness.wait_step()
        before = len(_sent(origin))
        # The message loop keeps reading while the turn runs, so this arrives in the middle of it.
        if change == "switch_user":
            await harness.handler._handle_auth_message(origin, {"auth_type": "sso", "session_token": bobs_token})
            reply = "auth_configured"
        else:
            await harness.handler._handle_logout(origin, {})
            reply = "logout_success"
        harness.advance()
        await harness.wait_step()
        harness.advance()
        await asyncio.wait_for(turn, 1)
        await asyncio.gather(*harness.handler._background_tasks)

        # Alice's tool call and answer are not for whoever holds the socket now.
        assert _types(origin)[before:] == [reply]
        assert _types(follower)[-3:] == ["tool_call_start", "ai_response", "conversation_updated"]
    finally:
        await harness.handler.shutdown()
        await store.close()


@pytest.mark.parametrize("verified", [True, False])
async def test_title_of_a_conversation_is_not_sent_to_its_tab_once_that_tab_is_someone_else(verified):
    store = await _make_store()
    harness = _LiveTurnHarness(store, _make_chat_graph())
    _, bobs_token = _sso_handler(harness, "bob")
    llm = _GatedTitleLLM()
    harness.handler._build_title_llm_client = lambda model_id=None: llm
    try:
        origin = await harness.connect("alice", verified=verified)
        alices_tab = await harness.connect("alice")
        harness.script([])
        await harness.handler._handle_chat_message(origin, {"message": "hello"})
        await asyncio.wait_for(llm.started.wait(), 1)

        await harness.handler._handle_auth_message(origin, {"auth_type": "sso", "session_token": bobs_token})
        llm.release.set()
        await asyncio.gather(*harness.handler._background_tasks)

        assert _frames(origin, "conversation_titled") == []
        # Alice's other tab still hears of it, if it was Alice (verified) who created it.
        assert len(_frames(alices_tab, "conversation_titled")) == (1 if verified else 0)
    finally:
        await harness.handler.shutdown()
        await store.close()


async def test_replay_to_a_tab_that_signs_out_while_the_history_goes_out_stops_there():
    store = await _make_store()
    harness = _LiveTurnHarness(store, _make_chat_graph())
    try:
        await store.create_conversation("conv-1", "alice")
        origin = await harness.connect("alice", "conv-1")
        harness.script([_CALLING, _TOOL_START])
        turn = asyncio.create_task(harness.handler._handle_chat_message(origin, {"message": "private"}))
        await harness.wait_step()
        loading = await harness.connect("alice")

        # Its shared session is logged out elsewhere while it accepts the history.
        async def sign_out_on_history(frame):
            if frame["type"] == "conversation_loaded":
                (await harness.manager.get_session(loading)).credentials = None

        loading.send_json = AsyncMock(side_effect=sign_out_on_history)
        await harness.handler._handle_conversation_load(loading, {"conversation_id": "conv-1"})
        harness.advance()
        await harness.wait_step()
        harness.advance()
        await asyncio.wait_for(turn, 1)

        assert _types(loading) == ["conversation_loaded"]
    finally:
        await harness.handler.shutdown()
        await store.close()


def _tool_loop_messages_at(ts: datetime):
    msgs = _tool_loop_messages()
    msgs[-1]["metadata"] = {"timestamp": ts.isoformat()}
    return msgs


async def test_conversation_load_leaves_recent_tool_loop_from_another_worker_alone():
    """Checkpoints are shared across workers: a recent tool-loop tail may be a
    turn running elsewhere, so it is reported in progress and not overwritten."""
    store = await _make_store()
    try:
        session = _make_session()
        chat_graph = _make_chat_graph()
        handler = _make_handler(session, conversation_store=store, chat_graph=chat_graph)
        await store.create_conversation("conv-1", "alice")
        chat_graph._checkpoints["conv-1"] = _tool_loop_messages_at(datetime.now())

        ws = _new_ws()
        await handler._handle_conversation_load(ws, {"conversation_id": "conv-1"})

        assert _sent(ws)[0]["in_progress"] is True
        assert _sent(ws)[0]["messages"][-1]["role"] == "tool"
        chat_graph.aupdate_state.assert_not_awaited()
    finally:
        await store.close()


async def test_conversation_load_repairs_tool_loop_once_its_lease_expires():
    store = await _make_store()
    try:
        session = _make_session()
        chat_graph = _make_chat_graph()
        handler = _make_handler(session, conversation_store=store, chat_graph=chat_graph)
        await store.create_conversation("conv-1", "alice")
        stale = datetime.now() - TOOL_LOOP_LEASE - TOOL_LOOP_LEASE / 10
        chat_graph._checkpoints["conv-1"] = _tool_loop_messages_at(stale)

        ws = _new_ws()
        await handler._handle_conversation_load(ws, {"conversation_id": "conv-1"})

        assert _sent(ws)[0]["in_progress"] is False
        assert chat_graph._checkpoints["conv-1"][-1]["metadata"]["interrupted"] is True
    finally:
        await store.close()


async def test_turn_start_waits_for_an_in_progress_load_repair():
    """A turn starting while a load is repairing the checkpoint must read the
    repaired history, not race the write."""
    store = await _make_store()
    try:
        session = _make_session()
        chat_graph = _make_chat_graph()
        handler = _make_handler(session, conversation_store=store, chat_graph=chat_graph)
        await store.create_conversation("conv-1", "alice")
        session.metadata["conversation_id"] = "conv-1"
        chat_graph._checkpoints["conv-1"] = _tool_loop_messages()

        writing = asyncio.Event()
        release = asyncio.Event()
        real_aupdate = chat_graph.aupdate_state.side_effect

        async def slow_aupdate(cfg, values):
            writing.set()
            await release.wait()
            await real_aupdate(cfg, values)

        chat_graph.aupdate_state.side_effect = slow_aupdate
        seen_at_start = []
        real_ainvoke = chat_graph.ainvoke.side_effect

        async def recording_ainvoke(inputs, config):
            seen_at_start.append([m["role"] for m in chat_graph._checkpoints["conv-1"]])
            return await real_ainvoke(inputs, config)

        chat_graph.ainvoke.side_effect = recording_ainvoke

        load = asyncio.create_task(handler._handle_conversation_load(_new_ws(), {"conversation_id": "conv-1"}))
        await writing.wait()
        turn = asyncio.create_task(handler._handle_chat_message(_new_ws(), {"message": "again"}))
        for _ in range(20):
            await asyncio.sleep(0)
        chat_graph.ainvoke.assert_not_awaited()

        release.set()
        await load
        await turn

        assert seen_at_start == [["user", "assistant", "tool", "assistant"]]
    finally:
        await store.close()


async def test_failed_turn_mid_tool_loop_persists_closing_assistant_message():
    session = _make_session()
    session.metadata["conversation_id"] = "conv-1"
    chat_graph = _make_chat_graph()
    store = MagicMock()
    store.record_turn = AsyncMock()
    handler = _make_handler(session, chat_graph=chat_graph, conversation_store=store)

    async def failing_ainvoke(inputs, config):
        chat_graph._checkpoints["conv-1"] = _tool_loop_messages()
        raise RuntimeError("bedrock exploded")

    chat_graph.ainvoke = AsyncMock(side_effect=failing_ainvoke)

    ws = _new_ws()
    await handler._handle_chat_message(ws, {"message": "validate job"})

    assert any(m["type"] == "ai_response" and m.get("error") for m in _sent(ws))
    msgs = chat_graph._checkpoints["conv-1"]
    assert [m["role"] for m in msgs] == ["user", "assistant", "tool", "assistant"]
    closing = msgs[-1]
    assert closing["content"] == websocket_handler._INTERRUPTED_TURN_MESSAGE
    assert closing["tool_calls"] == []
    assert closing["metadata"]["interrupted"] is True
    assert closing["metadata"]["message_id"]
    assert not handler.in_progress("conv-1")


async def test_cancelled_turn_mid_tool_loop_persists_closing_message_and_reraises():
    session = _make_session()
    session.metadata["conversation_id"] = "conv-1"
    chat_graph = _make_chat_graph()
    handler = _make_handler(session, chat_graph=chat_graph, conversation_store=MagicMock())

    async def cancelled_ainvoke(inputs, config):
        chat_graph._checkpoints["conv-1"] = _tool_loop_messages()
        raise asyncio.CancelledError()

    chat_graph.ainvoke = AsyncMock(side_effect=cancelled_ainvoke)

    with pytest.raises(asyncio.CancelledError):
        await handler._handle_chat_message(_new_ws(), {"message": "validate job"})

    msgs = chat_graph._checkpoints["conv-1"]
    assert msgs[-1]["role"] == "assistant"
    assert msgs[-1]["metadata"]["interrupted"] is True
    assert not handler.in_progress("conv-1")


async def test_interrupted_turn_answers_dangling_tool_calls_before_closing():
    """A turn cut off after the model requested tools but before any result
    was saved gets a synthetic tool result, so the next Bedrock call isn't
    rejected for a toolUse without a toolResult."""
    session = _make_session()
    session.metadata["conversation_id"] = "conv-1"
    chat_graph = _make_chat_graph()
    handler = _make_handler(session, chat_graph=chat_graph, conversation_store=MagicMock())

    async def failing_ainvoke(inputs, config):
        chat_graph._checkpoints["conv-1"] = _tool_loop_messages()[:2]
        raise RuntimeError("tool crashed")

    chat_graph.ainvoke = AsyncMock(side_effect=failing_ainvoke)

    await handler._handle_chat_message(_new_ws(), {"message": "validate job"})

    msgs = chat_graph._checkpoints["conv-1"]
    assert [m["role"] for m in msgs] == ["user", "assistant", "tool", "assistant"]
    assert msgs[2]["tool_results"] == [
        {"tool_call_id": "tc-1", "name": "get_job", "error": websocket_handler._INTERRUPTED_TURN_MESSAGE}
    ]
    assert msgs[-1]["metadata"]["interrupted"] is True


async def test_failed_turn_not_ending_mid_tool_loop_leaves_history_untouched():
    session = _make_session()
    session.metadata["conversation_id"] = "conv-1"
    chat_graph = _make_chat_graph()
    handler = _make_handler(session, chat_graph=chat_graph, conversation_store=MagicMock())

    async def failing_ainvoke(inputs, config):
        chat_graph._checkpoints["conv-1"] = [{"role": "user", "content": "hi", "metadata": {}}]
        raise RuntimeError("model rejected request")

    chat_graph.ainvoke = AsyncMock(side_effect=failing_ainvoke)

    await handler._handle_chat_message(_new_ws(), {"message": "hi"})

    chat_graph.aupdate_state.assert_not_awaited()
    assert chat_graph._checkpoints["conv-1"] == [{"role": "user", "content": "hi", "metadata": {}}]


# ---------------------------------------------------------------------------
# Auth gating
# ---------------------------------------------------------------------------


async def test_conversation_persistence_disabled_error_when_not_configured():
    session = _make_session()
    config = _make_config(conversation_persistence_enabled=False)
    handler = _make_handler(session, config=config, conversation_store=None)

    ws = _new_ws()
    await handler._handle_conversation_list(ws, {})

    sent = _sent(ws)
    assert sent[0]["type"] == "conversation_error"
    assert sent[0]["code"] == "conversation_persistence_disabled"


async def test_conversation_persistence_disabled_error_when_store_missing():
    session = _make_session()
    handler = _make_handler(session, conversation_store=None)  # config enabled, store not wired

    ws = _new_ws()
    await handler._handle_conversation_list(ws, {})

    sent = _sent(ws)
    assert sent[0]["code"] == "conversation_persistence_disabled"


async def test_unauthorized_conversation_error_for_anonymous_session():
    store = await _make_store()
    try:
        session = _make_session(user_id=None)
        handler = _make_handler(session, conversation_store=store)

        ws = _new_ws()
        await handler._handle_conversation_list(ws, {})

        sent = _sent(ws)
        assert sent[0]["type"] == "conversation_error"
        assert sent[0]["code"] == "unauthorized_conversation"
    finally:
        await store.close()


# ---------------------------------------------------------------------------
# IDOR protection
# ---------------------------------------------------------------------------


async def test_conversation_load_of_other_users_conversation_is_not_found():
    store = await _make_store()
    try:
        await store.create_conversation("bobs-conv", "bob")
        session = _make_session(user_id="alice")
        handler = _make_handler(session, conversation_store=store)

        ws = _new_ws()
        await handler._handle_conversation_load(ws, {"conversation_id": "bobs-conv"})

        sent = _sent(ws)
        assert sent[0]["type"] == "conversation_error"
        assert sent[0]["code"] == "conversation_not_found"
        assert session.metadata.get("conversation_id") is None
    finally:
        await store.close()


async def test_conversation_delete_of_other_users_conversation_is_not_found():
    store = await _make_store()
    try:
        await store.create_conversation("bobs-conv", "bob")
        session = _make_session(user_id="alice")
        handler = _make_handler(session, conversation_store=store)

        ws = _new_ws()
        await handler._handle_conversation_delete(ws, {"conversation_id": "bobs-conv"})

        sent = _sent(ws)
        assert sent[0]["code"] == "conversation_not_found"
        # Bob's conversation must still exist.
        assert await store.get_conversation("bobs-conv") is not None
    finally:
        await store.close()


# ---------------------------------------------------------------------------
# conversation_delete_bulk
# ---------------------------------------------------------------------------


async def test_conversation_delete_bulk_removes_only_owned_ids():
    store = await _make_store()
    try:
        await store.create_conversation("c1", "alice")
        await store.create_conversation("c2", "alice")
        await store.create_conversation("bobs-conv", "bob")
        session = _make_session(user_id="alice")
        handler = _make_handler(session, conversation_store=store)

        ws = _new_ws()
        await handler._handle_conversation_delete_bulk(
            ws, {"conversation_ids": ["c1", "c2", "bobs-conv", "never-existed"]}
        )

        sent = _sent(ws)
        assert sent[0]["type"] == "conversation_bulk_deleted"
        assert sorted(sent[0]["deleted_ids"]) == ["c1", "c2"]
        assert sent[0]["active_conversation_deleted"] is False
        assert await store.get_conversation("c1") is None
        assert await store.get_conversation("c2") is None
        # Bob's conversation must still exist.
        assert await store.get_conversation("bobs-conv") is not None
    finally:
        await store.close()


async def test_conversation_delete_bulk_clears_active_conversation_when_included():
    store = await _make_store()
    try:
        await store.create_conversation("c1", "alice")
        session = _make_session(user_id="alice")
        session.metadata["conversation_id"] = "c1"
        session.metadata["feedback_meta"] = {"some": "state"}
        handler = _make_handler(session, conversation_store=store)

        ws = _new_ws()
        await handler._handle_conversation_delete_bulk(ws, {"conversation_ids": ["c1"]})

        sent = _sent(ws)
        assert sent[0]["deleted_ids"] == ["c1"]
        assert sent[0]["active_conversation_deleted"] is True
        assert session.metadata.get("conversation_id") is None
        assert "feedback_meta" not in session.metadata
    finally:
        await store.close()


async def test_conversation_delete_bulk_rejects_empty_or_malformed_ids():
    store = await _make_store()
    try:
        session = _make_session()
        handler = _make_handler(session, conversation_store=store)

        for bad_payload in [{"conversation_ids": []}, {"conversation_ids": "c1"}, {"conversation_ids": [1, 2]}, {}]:
            ws = _new_ws()
            await handler._handle_conversation_delete_bulk(ws, bad_payload)
            sent = _sent(ws)
            assert sent[0]["type"] == "conversation_error"
            assert sent[0]["code"] == "invalid_conversation_request"
    finally:
        await store.close()


async def test_conversation_delete_bulk_rejects_oversized_id_list():
    """Every id becomes a bound parameter in one statement — an unbounded
    list would blow past SQLite's variable limit."""
    store = await _make_store()
    try:
        await store.create_conversation("c1", "alice")
        session = _make_session(user_id="alice")
        handler = _make_handler(session, conversation_store=store)

        too_many = [f"conv-{i}" for i in range(websocket_handler._CONVERSATION_DELETE_BULK_MAX_IDS + 1)]
        ws = _new_ws()
        await handler._handle_conversation_delete_bulk(ws, {"conversation_ids": too_many})

        sent = _sent(ws)
        assert sent[0]["type"] == "conversation_error"
        assert sent[0]["code"] == "invalid_conversation_request"
        # Nothing may be deleted when the request is rejected.
        assert await store.get_conversation("c1") is not None
    finally:
        await store.close()


async def test_conversation_delete_bulk_deduplicates_ids():
    """Duplicates must collapse (they'd otherwise count double against the
    id cap) and be reported once in ``deleted_ids``."""
    store = await _make_store()
    try:
        await store.create_conversation("c1", "alice")
        session = _make_session(user_id="alice")
        handler = _make_handler(session, conversation_store=store)

        ws = _new_ws()
        await handler._handle_conversation_delete_bulk(ws, {"conversation_ids": ["c1", "c1", "c1"]})

        sent = _sent(ws)
        assert sent[0]["deleted_ids"] == ["c1"]
        assert await store.get_conversation("c1") is None
    finally:
        await store.close()


async def test_conversation_rename_of_other_users_conversation_is_not_found():
    store = await _make_store()
    try:
        await store.create_conversation("bobs-conv", "bob", title="Original")
        session = _make_session(user_id="alice")
        handler = _make_handler(session, conversation_store=store)

        ws = _new_ws()
        await handler._handle_conversation_rename(ws, {"conversation_id": "bobs-conv", "title": "Hijacked"})

        sent = _sent(ws)
        assert sent[0]["code"] == "conversation_not_found"
        row = await store.get_conversation("bobs-conv")
        assert row["title"] == "Original"
    finally:
        await store.close()


@pytest.mark.parametrize("payload", [{"title": None}, {"title": ""}, {"title": "   "}, {"title": 42}, {}])
async def test_conversation_rename_rejects_blank_or_null_title_and_keeps_previous(payload):
    store = await _make_store()
    try:
        await store.create_conversation("conv-1", "alice", title="Original")
        handler = _make_handler(_make_session(), conversation_store=store)

        ws = _new_ws()
        await handler._handle_conversation_rename(ws, {"conversation_id": "conv-1", **payload})

        sent = _sent(ws)
        assert sent[0]["type"] == "conversation_error"
        assert sent[0]["code"] == "invalid_conversation_request"
        assert (await store.get_conversation("conv-1"))["title"] == "Original"
    finally:
        await store.close()


async def test_conversation_rename_trims_and_persists_title():
    store = await _make_store()
    try:
        await store.create_conversation("conv-1", "alice", title="Original")
        handler = _make_handler(_make_session(), conversation_store=store)

        ws = _new_ws()
        await handler._handle_conversation_rename(ws, {"conversation_id": "conv-1", "title": "  Job 42  "})

        sent = _sent(ws)
        assert sent[0]["type"] == "conversation_renamed"
        assert sent[0]["title"] == "Job 42"
        assert (await store.get_conversation("conv-1"))["title"] == "Job 42"
    finally:
        await store.close()


# ---------------------------------------------------------------------------
# Lazy conversation creation + record_turn
# ---------------------------------------------------------------------------


async def test_chat_message_lazily_creates_conversation_once():
    store = await _make_store()
    try:
        session = _make_session()
        handler = _make_handler(session, conversation_store=store)
        handler._build_title_llm_client = lambda model_id=None: None  # keep titling on the fallback path

        ws1 = _new_ws()
        await handler._handle_chat_message(ws1, {"message": "hello"})
        sent1 = _sent(ws1)
        types1 = [m["type"] for m in sent1]
        assert "conversation_created" in types1
        conv_id = next(m["conversation_id"] for m in sent1 if m["type"] == "conversation_created")

        row = await store.get_conversation(conv_id)
        assert row["message_count"] == 1

        # Let the fire-and-forget titling task settle before the second turn.
        for t in list(handler._background_tasks):
            await t

        ws2 = _new_ws()
        await handler._handle_chat_message(ws2, {"message": "second message"})
        sent2 = _sent(ws2)
        types2 = [m["type"] for m in sent2]
        assert "conversation_created" not in types2
        ai_response = next(m for m in sent2 if m["type"] == "ai_response")
        assert ai_response["conversation_id"] == conv_id

        row = await store.get_conversation(conv_id)
        assert row["message_count"] == 2
    finally:
        await store.close()


async def test_chat_message_degrades_to_session_id_when_create_conversation_fails():
    """A transient conversation-store failure (DB down, connection dropped,
    etc.) must not block chat delivery — conversation persistence is
    optional, so the turn should fall back to session_id as thread_id
    rather than surfacing an error ai_response."""
    session = _make_session()
    chat_graph = _make_chat_graph()

    failing_store = MagicMock()
    failing_store.create_conversation = AsyncMock(side_effect=RuntimeError("db unavailable"))

    handler = _make_handler(session, chat_graph=chat_graph, conversation_store=failing_store)

    ws = _new_ws()
    await handler._handle_chat_message(ws, {"message": "hello"})

    sent = _sent(ws)
    types = [m["type"] for m in sent]
    assert "conversation_created" not in types
    ai_response = next(m for m in sent if m["type"] == "ai_response")
    assert ai_response["conversation_id"] is None
    assert "message" in ai_response and ai_response["message"]  # real assistant reply, not an error envelope
    assert not ai_response.get("error")

    # The graph turn actually ran against session_id, not a dropped/never-created conversation_id.
    chat_graph.ainvoke.assert_awaited_once()
    _, kwargs = chat_graph.ainvoke.await_args
    assert kwargs["config"]["configurable"]["thread_id"] == session.session_id

    # No stale conversation_id was recorded, so the next turn retries lazy-creation.
    assert session.metadata.get("conversation_id") is None
    failing_store.record_turn.assert_not_called()


async def test_anonymous_session_never_gets_persisted_conversation():
    store = await _make_store()
    try:
        session = _make_session(user_id=None)
        handler = _make_handler(session, conversation_store=store)

        ws = _new_ws()
        await handler._handle_chat_message(ws, {"message": "hello"})

        sent = _sent(ws)
        assert "conversation_created" not in [m["type"] for m in sent]
        ai_response = next(m for m in sent if m["type"] == "ai_response")
        assert ai_response["conversation_id"] is None
        assert await store.get_conversation_count("anonymous") == 0
        assert session.metadata.get("conversation_id") is None
    finally:
        await store.close()


async def test_chat_message_legacy_behavior_when_persistence_disabled():
    config = _make_config(conversation_persistence_enabled=False)
    session = _make_session()
    chat_graph = _make_chat_graph()
    handler = _make_handler(session, config=config, chat_graph=chat_graph, conversation_store=None)

    ws = _new_ws()
    await handler._handle_chat_message(ws, {"message": "hello"})

    # thread_id falls back to session_id exactly as before this feature existed.
    chat_graph.ainvoke.assert_awaited_once()
    _, kwargs = chat_graph.ainvoke.await_args
    assert kwargs["config"]["configurable"]["thread_id"] == session.session_id

    sent = _sent(ws)
    ai_response = next(m for m in sent if m["type"] == "ai_response")
    assert ai_response["conversation_id"] is None


# ---------------------------------------------------------------------------
# Auto-titling broadcast
# ---------------------------------------------------------------------------


async def test_conversation_titled_broadcast_after_background_task_completes():
    store = await _make_store()
    try:
        session = _make_session()
        handler = _make_handler(session, conversation_store=store)

        class _FakeAI:
            content = "A Generated Title"

        class _FakeLLM:
            async def ainvoke(self, messages):
                return _FakeAI()

        handler._build_title_llm_client = lambda model_id=None: _FakeLLM()

        ws = _new_ws()
        await handler._handle_chat_message(ws, {"message": "hello"})

        # Titling hasn't necessarily run yet — it's fire-and-forget.
        for t in list(handler._background_tasks):
            await t

        sent = _sent(ws)
        titled = [m for m in sent if m["type"] == "conversation_titled"]
        assert len(titled) == 1
        conv_id = next(m["conversation_id"] for m in sent if m["type"] == "conversation_created")
        assert titled[0]["conversation_id"] == conv_id
        assert titled[0]["title"] == "A Generated Title"

        row = await store.get_conversation(conv_id)
        assert row["title"] == "A Generated Title"
        assert len(handler._background_tasks) == 0  # done-callback cleaned up
    finally:
        await store.close()


async def test_conversation_titled_not_broadcast_on_second_turn():
    store = await _make_store()
    try:
        session = _make_session()
        handler = _make_handler(session, conversation_store=store)
        handler._build_title_llm_client = lambda model_id=None: None

        ws1 = _new_ws()
        await handler._handle_chat_message(ws1, {"message": "hello"})
        for t in list(handler._background_tasks):
            await t

        ws2 = _new_ws()
        await handler._handle_chat_message(ws2, {"message": "again"})
        for t in list(handler._background_tasks):
            await t

        sent2 = _sent(ws2)
        assert "conversation_titled" not in [m["type"] for m in sent2]
    finally:
        await store.close()


async def test_titling_failure_is_swallowed_and_does_not_affect_chat_delivery():
    store = await _make_store()
    try:
        session = _make_session()
        handler = _make_handler(session, conversation_store=store)

        class _FailingLLM:
            async def ainvoke(self, messages):
                raise RuntimeError("boom")

        handler._build_title_llm_client = lambda model_id=None: _FailingLLM()

        ws = _new_ws()
        await handler._handle_chat_message(ws, {"message": "hello"})
        for t in list(handler._background_tasks):
            await t

        sent = _sent(ws)
        # ai_response still delivered even though titling failed internally
        # (the titler's own fallback still succeeds, so a title IS applied —
        # only a raise from generate_conversation_title itself, or from the
        # store/send afterward, would be swallowed here).
        assert any(m["type"] == "ai_response" for m in sent)
    finally:
        await store.close()


# ---------------------------------------------------------------------------
# Regression (XMGPLAT-12043): a manual rename must never be overwritten by an
# in-flight auto-title.
# ---------------------------------------------------------------------------


class _GatedTitleLLM:
    """Title LLM that blocks until ``release`` is set, so a test can rename mid-generation."""

    def __init__(self, title="A Generated Title"):
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.calls = 0
        self._title = title

    async def ainvoke(self, messages):
        self.calls += 1
        self.started.set()
        await self.release.wait()
        return SimpleNamespace(content=self._title)


async def _start_conversation_with_gated_title(handler, llm):
    handler._build_title_llm_client = lambda model_id=None: llm
    ws = _new_ws()
    await handler._handle_chat_message(ws, {"message": "hello"})
    conv_id = next(m["conversation_id"] for m in _sent(ws) if m["type"] == "conversation_created")
    return ws, conv_id


async def test_ws_rename_during_title_generation_cancels_auto_title():
    store = await _make_store()
    try:
        handler = _make_handler(_make_session(), conversation_store=store)
        llm = _GatedTitleLLM()
        ws, conv_id = await _start_conversation_with_gated_title(handler, llm)
        await asyncio.wait_for(llm.started.wait(), timeout=1)
        title_task = handler._pending_title_tasks[conv_id]

        await handler._handle_conversation_rename(ws, {"conversation_id": conv_id, "title": "My Title"})
        llm.release.set()
        await asyncio.gather(*handler._background_tasks, return_exceptions=True)
        await asyncio.sleep(0)  # a task's done-callback (which discards it) can run after gather() returns

        assert title_task.cancelled()
        assert conv_id not in handler._pending_title_tasks
        assert len(handler._background_tasks) == 0
        assert (await store.get_conversation(conv_id))["title"] == "My Title"
        types = [m["type"] for m in _sent(ws)]
        assert "conversation_renamed" in types
        assert "conversation_titled" not in types
    finally:
        await store.close()


async def test_rename_from_elsewhere_during_title_generation_is_kept():
    """A rename this handler can't cancel (REST PATCH, another worker) is
    still protected by the conditional write."""
    store = await _make_store()
    try:
        handler = _make_handler(_make_session(), conversation_store=store)
        llm = _GatedTitleLLM()
        ws, conv_id = await _start_conversation_with_gated_title(handler, llm)
        await asyncio.wait_for(llm.started.wait(), timeout=1)

        await store.update_conversation(conv_id, title="My Title")
        llm.release.set()
        await asyncio.gather(*handler._background_tasks)

        assert (await store.get_conversation(conv_id))["title"] == "My Title"
        assert "conversation_titled" not in [m["type"] for m in _sent(ws)]
    finally:
        await store.close()


async def test_auto_title_skipped_when_conversation_already_titled():
    store = await _make_store()
    try:
        await store.create_conversation("conv-1", "alice", title="My Title")
        handler = _make_handler(_make_session(), conversation_store=store)
        llm = _GatedTitleLLM()
        llm.release.set()
        handler._build_title_llm_client = lambda model_id=None: llm

        ws = _new_ws()
        await handler._generate_and_apply_title(ws, "conv-1", [{"role": "user", "content": "hello"}])

        assert llm.calls == 0
        assert (await store.get_conversation("conv-1"))["title"] == "My Title"
        assert _sent(ws) == []
    finally:
        await store.close()


async def test_rename_of_conversation_without_pending_title_is_unaffected():
    store = await _make_store()
    try:
        await store.create_conversation("conv-1", "alice")
        handler = _make_handler(_make_session(), conversation_store=store)

        ws = _new_ws()
        await handler._handle_conversation_rename(ws, {"conversation_id": "conv-1", "title": "My Title"})

        assert _sent(ws)[0]["type"] == "conversation_renamed"
        assert (await store.get_conversation("conv-1"))["title"] == "My Title"
    finally:
        await store.close()


@pytest.mark.parametrize("initial_title", [None, ""])
async def test_set_title_if_unset_writes_only_untitled_conversations(initial_title):
    store = await _make_store()
    try:
        await store.create_conversation("untitled", "alice", title=initial_title)
        await store.create_conversation("titled", "alice", title="Manual")

        assert await store.set_title_if_unset("untitled", "Auto") is True
        assert await store.set_title_if_unset("titled", "Auto") is False
        assert await store.set_title_if_unset("missing", "Auto") is False

        assert (await store.get_conversation("untitled"))["title"] == "Auto"
        assert (await store.get_conversation("titled"))["title"] == "Manual"
    finally:
        await store.close()


# ---------------------------------------------------------------------------
# Regression: _active_thread_id must agree with _handle_chat_message's
# use_conversation_persistence gate, not just the raw config flag.
# ---------------------------------------------------------------------------


async def test_history_falls_back_to_session_id_when_persistence_enabled_but_store_not_wired():
    """conversation_persistence_enabled=True with no store configured must
    not break legacy history for the session's own chat turns — chat itself
    falls back to session_id as thread_id in this case, so history/clear/
    feedback must follow the same thread_id, not report "no active
    conversation"."""
    session = _make_session()
    chat_graph = _make_chat_graph()
    handler = _make_handler(session, chat_graph=chat_graph, conversation_store=None)

    ws_chat = _new_ws()
    await handler._handle_chat_message(ws_chat, {"message": "hello"})
    sent_chat = _sent(ws_chat)
    assert "conversation_created" not in [m["type"] for m in sent_chat]

    ws_history = _new_ws()
    await handler._handle_history_request(ws_history, {})
    sent_history = _sent(ws_history)
    assert sent_history[0]["type"] == "history"
    assert len(sent_history[0]["messages"]) == 2  # user + assistant


async def test_history_falls_back_to_session_id_for_anonymous_session_when_persistence_enabled():
    store = await _make_store()
    try:
        session = _make_session(user_id=None)
        chat_graph = _make_chat_graph()
        handler = _make_handler(session, chat_graph=chat_graph, conversation_store=store)

        ws_chat = _new_ws()
        await handler._handle_chat_message(ws_chat, {"message": "hello"})

        ws_history = _new_ws()
        await handler._handle_history_request(ws_history, {})
        sent_history = _sent(ws_history)
        assert sent_history[0]["type"] == "history"
        assert len(sent_history[0]["messages"]) == 2
    finally:
        await store.close()


async def test_clear_history_falls_back_to_session_id_when_store_not_wired():
    session = _make_session()
    chat_graph = _make_chat_graph()
    handler = _make_handler(session, chat_graph=chat_graph, conversation_store=None)

    ws_chat = _new_ws()
    await handler._handle_chat_message(ws_chat, {"message": "hello"})

    ws_clear = _new_ws()
    await handler._handle_clear_history(ws_clear, {})
    sent_clear = _sent(ws_clear)
    assert sent_clear[0]["type"] == "history_cleared"
    # The checkpoint under session_id (not "no active conversation") was cleared.
    assert chat_graph._checkpoints[session.session_id] == []


async def test_active_thread_id_matches_chat_message_gate_directly():
    """Direct unit check that _active_thread_id and the chat-message gate
    never diverge, across all four (persistence, store, user_id) combinations."""
    chat_graph = _make_chat_graph()

    for persistence_enabled, has_store, user_id in [
        (False, True, "alice"),
        (True, False, "alice"),
        (True, True, None),
        (True, True, "alice"),
    ]:
        session = _make_session(user_id=user_id)
        config = _make_config(conversation_persistence_enabled=persistence_enabled)
        store = MagicMock() if has_store else None
        handler = _make_handler(session, config=config, chat_graph=chat_graph, conversation_store=store)

        expect_conversation_thread_id = persistence_enabled and has_store and bool(user_id)
        if expect_conversation_thread_id:
            session.metadata["conversation_id"] = "some-conv-id"
            assert handler._active_thread_id(session) == "some-conv-id"
        else:
            assert handler._active_thread_id(session) == session.session_id


# ---------------------------------------------------------------------------
# XMGPLAT-11842: reconnect with an in-use preferred_session_id through the
# real handle_connection entry point (not just ChatSessionManager directly)
# ---------------------------------------------------------------------------


def _live_ws():
    """A WebSocket double that stays "open": receive_text() blocks forever
    (an unset asyncio.Event), matching a connection whose message loop is
    actually running, rather than one that disconnects immediately.

    Sets ``reached_message_loop`` the moment ``receive_text()`` is first
    called, so callers can deterministically wait for ``handle_connection``
    to have finished session setup instead of a fixed sleep (which can be
    too short on a loaded CI worker and race the following assertions).
    """
    reached_message_loop = asyncio.Event()

    async def _never_resolves():
        reached_message_loop.set()
        await asyncio.Event().wait()

    ws = MagicMock()
    ws.accept = AsyncMock()
    ws.send_json = AsyncMock()
    ws.close = AsyncMock()
    ws.headers = {}
    ws.cookies = {}
    ws.receive_text = AsyncMock(side_effect=_never_resolves)
    ws.reached_message_loop = reached_message_loop
    return ws


def _sso_user_info(user_id):
    """A verified-SSO ``_validate_sso_token_and_extract_user`` return value."""
    from autolangchat.auth_handler import AuthType, Credentials

    return {
        "user_id": user_id,
        "credentials": Credentials(auth_type=AuthType.SSO),
        "auth_handler": MagicMock(),
        "metadata": {},
        "display_name": user_id,
    }


async def test_handle_connection_reconnect_while_open_evicts_stale_connection():
    """A second connection presenting the same session_id as an already-live
    connection must evict the stale one (closing its socket) instead of
    leaving the old connection's mapping dangling to later pop the
    replacement session (XMGPLAT-11842)."""
    cfg = _make_config(max_sessions=100, session_timeout=3600, sso_session_secret=None)
    session_manager = ChatSessionManager(cfg)
    handler = WebSocketChatHandler(session_manager=session_manager, config=cfg, chat_graph=_make_chat_graph())

    preferred = str(uuid.uuid4())
    old_ws = _live_ws()
    new_ws = _live_ws()

    old_task = asyncio.create_task(handler.handle_connection(old_ws, user_id="alice", preferred_session_id=preferred))
    await asyncio.wait_for(old_ws.reached_message_loop.wait(), timeout=2)

    session = await session_manager.get_session_by_id(preferred)
    assert session is not None and session.websocket is old_ws

    new_task = asyncio.create_task(handler.handle_connection(new_ws, user_id="alice", preferred_session_id=preferred))
    await asyncio.wait_for(new_ws.reached_message_loop.wait(), timeout=2)

    try:
        session = await session_manager.get_session_by_id(preferred)
        assert session is not None and session.websocket is new_ws

        old_ws.close.assert_awaited_once()

        new_established = [m for m in _sent(new_ws) if m["type"] == "connection_established"]
        assert new_established and new_established[0]["session_id"] == preferred
    finally:
        for task in (old_task, new_task):
            task.cancel()
        for task in (old_task, new_task):
            try:
                await task
            except asyncio.CancelledError:
                pass


async def test_handle_connection_reconnect_unauthenticated_claim_cannot_take_over_sso_session():
    """XMGPLAT-11842 security regression: the ownership check must compare
    *verified* identities, not raw client-supplied ones. The ``user_id``
    query parameter is fully client-controlled (see
    ``autolangchat/plugin.py``'s ``websocket_chat`` route), so an attacker
    who merely knows (or guesses) a victim's user_id and active session_id
    must not be able to evict that live, SSO-authenticated connection by
    claiming the same ``user_id`` without presenting a valid SSO session."""
    cfg = _make_config(max_sessions=100, session_timeout=3600, sso_session_secret="s3cr3t-session-secret")
    session_manager = ChatSessionManager(cfg)
    handler = WebSocketChatHandler(
        session_manager=session_manager,
        config=cfg,
        chat_graph=_make_chat_graph(),
        sso_session_store=MagicMock(),
    )
    handler._validate_sso_token_and_extract_user = AsyncMock(return_value=_sso_user_info("alice"))

    preferred = str(uuid.uuid4())
    old_ws = _live_ws()
    old_ws.cookies = {"sso_session_token": "valid-token"}
    new_ws = _live_ws()
    # No SSO cookie on the new connection: an unauthenticated claim.
    new_ws.cookies = {}

    old_task = asyncio.create_task(handler.handle_connection(old_ws, preferred_session_id=preferred))
    await asyncio.wait_for(old_ws.reached_message_loop.wait(), timeout=2)

    try:
        await asyncio.wait_for(
            handler.handle_connection(new_ws, user_id="alice", preferred_session_id=preferred), timeout=2
        )

        session = await session_manager.get_session_by_id(preferred)
        assert session is not None and session.websocket is old_ws and session.user_id == "alice"

        errors = [m for m in _sent(new_ws) if m["type"] == "error"]
        assert errors and "different user" in errors[0]["message"]
        new_ws.close.assert_awaited_once()
        assert new_ws.close.await_args.kwargs.get("code") == 1008

        old_ws.close.assert_not_called()
    finally:
        old_task.cancel()
        try:
            await old_task
        except asyncio.CancelledError:
            pass
