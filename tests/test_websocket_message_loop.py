"""XMGPLAT-11999: the message loop keeps reading while a chat turn runs.

A turn used to run inline in ``_message_loop``, so nothing else on the socket
was read until it finished: pings went unanswered (the client's heartbeat
closed the socket mid-turn) and ``conversation_load`` waited for the turn.
"""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from starlette.websockets import WebSocketDisconnect

from autolangchat.artifacts import ArtifactError
from autolangchat.config import ChatConfig
from autolangchat.db import SQLiteConversationStore
from autolangchat.session_manager import ChatSessionManager
from autolangchat.websocket_handler import _THINKING_MESSAGE, WebSocketChatHandler


def _make_config():
    config = MagicMock()
    config.timeout = 30.0
    config.require_tool_auth = False
    config.include_auth_info_in_prompts = False
    config.feedback_allow_anonymous = False
    config.conversation_persistence_enabled = False
    config.enable_dynamic_overrides = False
    config.max_parallel_replies_per_user = 6
    return config


class _GatedGraph:
    """A chat graph whose turn blocks until the test releases it."""

    def __init__(self):
        self.release = asyncio.Event()
        self.running = asyncio.Event()
        self.cancelled = False
        self.finished = False
        self.updates = []

    async def ainvoke(self, inputs, config):
        self.running.set()
        await config["configurable"]["on_progress"]({"type": "typing", "message": "Calling get_jobs... (1/1)"})
        try:
            await self.release.wait()
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        self.finished = True
        return {
            "messages": [{"role": "assistant", "content": "done", "metadata": {"message_id": "m-1"}}],
            "metadata": {},
            "kb_results": [],
        }

    async def aget_state(self, cfg):
        return SimpleNamespace(values={"messages": []})

    async def aupdate_state(self, cfg, values):
        self.updates.append(values)


class _QueueSocket:
    """A WebSocket fed frame by frame; ``None`` disconnects."""

    def __init__(self):
        self.inbox: asyncio.Queue = asyncio.Queue()
        self.sent = []
        self.send_json = AsyncMock(side_effect=self.sent.append)
        self.close = AsyncMock()

    async def receive_text(self):
        frame = await self.inbox.get()
        if frame is None:
            raise WebSocketDisconnect()
        return json.dumps(frame)

    def types(self):
        return [m.get("type") for m in self.sent]


def _make_handler(graph, conversation_store=None):
    """``conversation_store`` switches on persistence for a signed-in user whose active conversation is ``c-1``."""
    persisted = conversation_store is not None
    session = SimpleNamespace(
        session_id="s-1",
        user_id="u-1" if persisted else None,
        credentials=None,
        auth_handler=None,
        metadata={"conversation_id": "c-1"} if persisted else {},
    )
    session_manager = MagicMock()
    session_manager.get_session = AsyncMock(return_value=session)
    config = _make_config()
    config.conversation_persistence_enabled = persisted
    return WebSocketChatHandler(
        session_manager=session_manager,
        config=config,
        chat_graph=graph,
        conversation_store=conversation_store,
    )


class _GatedConversationStore:
    """A conversation store whose ``record_turn`` blocks until the test releases it."""

    def __init__(self):
        self.release = asyncio.Event()
        self.recording = 0

    async def record_turn(self, conversation_id):
        self.recording += 1
        await self.release.wait()


async def _until(predicate, timeout=2.0):
    async def poll():
        while not predicate():
            await asyncio.sleep(0.01)

    await asyncio.wait_for(poll(), timeout)


async def test_ping_is_answered_while_a_turn_runs():
    graph = _GatedGraph()
    ws = _QueueSocket()
    loop = asyncio.create_task(_make_handler(graph)._message_loop(ws))

    await ws.inbox.put({"type": "chat", "message": "analyse"})
    await asyncio.wait_for(graph.running.wait(), 2)
    await ws.inbox.put({"type": "ping"})
    await _until(lambda: "pong" in ws.types())

    assert "ai_response" not in ws.types()
    graph.release.set()
    await _until(lambda: "ai_response" in ws.types())
    await ws.inbox.put(None)
    await asyncio.wait_for(loop, 2)


async def test_second_chat_in_the_same_conversation_during_a_turn_is_refused():
    graph = _GatedGraph()
    ws = _QueueSocket()
    loop = asyncio.create_task(_make_handler(graph)._message_loop(ws))

    await ws.inbox.put({"type": "chat", "message": "first"})
    await asyncio.wait_for(graph.running.wait(), 2)
    await ws.inbox.put({"type": "chat", "message": "second"})
    await _until(lambda: "error" in ws.types())

    refusal = next(m for m in ws.sent if m["type"] == "error")
    assert refusal["code"] == "reply_in_progress"
    graph.release.set()
    await ws.inbox.put(None)
    await asyncio.wait_for(loop, 2)
    assert ws.types().count("ai_response") == 1


async def test_disconnect_mid_turn_lets_the_turn_finish():
    graph = _GatedGraph()
    ws = _QueueSocket()
    loop = asyncio.create_task(_make_handler(graph)._message_loop(ws))

    await ws.inbox.put({"type": "chat", "message": "analyse"})
    await asyncio.wait_for(graph.running.wait(), 2)
    await ws.inbox.put(None)
    await asyncio.sleep(0.05)

    assert not loop.done()
    graph.release.set()
    await asyncio.wait_for(loop, 2)
    assert graph.finished and not graph.cancelled


async def test_socket_closed_before_the_answer_still_records_the_turn():
    # The reported failure: the client's socket closed after the tool calls, so delivering the
    # answer raised. The turn must still be recorded so the reconnected client can reload it.
    graph = _GatedGraph()
    store = _GatedConversationStore()
    store.release.set()
    ws = _QueueSocket()
    handler = _make_handler(graph, conversation_store=store)
    loop = asyncio.create_task(handler._message_loop(ws))

    await ws.inbox.put({"type": "chat", "message": "analyse"})
    await asyncio.wait_for(graph.running.wait(), 2)
    await ws.inbox.put(None)
    ws.send_json.side_effect = RuntimeError('Cannot call "send" once a close message has been sent.')
    graph.release.set()
    await asyncio.wait_for(loop, 2)

    assert graph.finished
    assert store.recording == 1
    assert handler._total_errors == 0
    attempted = [call.args[0]["type"] for call in ws.send_json.await_args_list[len(ws.sent) :]]
    assert attempted == ["ai_response"]


async def test_cancelling_the_loop_cancels_the_turn():
    graph = _GatedGraph()
    ws = _QueueSocket()
    loop = asyncio.create_task(_make_handler(graph)._message_loop(ws))

    await ws.inbox.put({"type": "chat", "message": "analyse"})
    await asyncio.wait_for(graph.running.wait(), 2)
    loop.cancel()

    await _until(lambda: graph.cancelled)
    assert not graph.finished


async def test_clear_during_a_turn_is_refused_without_failing_the_turn():
    graph = _GatedGraph()
    ws = _QueueSocket()
    loop = asyncio.create_task(_make_handler(graph)._message_loop(ws))

    await ws.inbox.put({"type": "chat", "message": "analyse"})
    await asyncio.wait_for(graph.running.wait(), 2)
    await ws.inbox.put({"type": "clear"})
    await _until(lambda: "conversation_error" in ws.types())

    refusal = next(m for m in ws.sent if m["type"] == "conversation_error")
    assert refusal["code"] == "turn_in_progress"
    assert graph.updates == []
    assert "error" not in ws.types() and "history_cleared" not in ws.types()

    graph.release.set()
    await _until(lambda: "ai_response" in ws.types())
    await asyncio.sleep(0.05)
    await ws.inbox.put({"type": "clear"})
    await _until(lambda: "history_cleared" in ws.types())
    assert graph.updates == [{"messages": [], "metadata": {}}]

    await ws.inbox.put(None)
    await asyncio.wait_for(loop, 2)


async def test_follow_up_is_accepted_while_the_previous_turn_records_itself():
    graph = _GatedGraph()
    store = _GatedConversationStore()
    ws = _QueueSocket()
    loop = asyncio.create_task(_make_handler(graph, conversation_store=store)._message_loop(ws))

    graph.release.set()
    await ws.inbox.put({"type": "chat", "message": "first"})
    await _until(lambda: store.recording == 1)
    await ws.inbox.put({"type": "chat", "message": "second"})
    await _until(lambda: store.recording == 2)

    assert ws.types().count("ai_response") == 2
    assert "error" not in ws.types()

    store.release.set()
    await ws.inbox.put(None)
    await asyncio.wait_for(loop, 2)


async def test_progress_and_answer_frames_carry_the_turn_conversation():
    graph = _GatedGraph()
    store = _GatedConversationStore()
    store.release.set()
    graph.release.set()
    ws = _QueueSocket()
    loop = asyncio.create_task(_make_handler(graph, conversation_store=store)._message_loop(ws))

    await ws.inbox.put({"type": "chat", "message": "analyse"})
    await _until(lambda: "ai_response" in ws.types())
    await ws.inbox.put(None)
    await asyncio.wait_for(loop, 2)

    progress = [m for m in ws.sent if m["type"] == "typing" and m["message"].startswith("Calling")]
    assert [m["conversation_id"] for m in progress] == ["c-1"]
    answer = next(m for m in ws.sent if m["type"] == "ai_response")
    assert answer["conversation_id"] == "c-1"


async def test_a_failed_turn_reports_its_conversation():
    graph = _GatedGraph()
    graph.ainvoke = AsyncMock(side_effect=RuntimeError("boom"))
    store = _GatedConversationStore()
    ws = _QueueSocket()
    loop = asyncio.create_task(_make_handler(graph, conversation_store=store)._message_loop(ws))

    await ws.inbox.put({"type": "chat", "message": "analyse"})
    await _until(lambda: "ai_response" in ws.types())
    await ws.inbox.put(None)
    await asyncio.wait_for(loop, 2)

    failure = next(m for m in ws.sent if m["type"] == "ai_response")
    assert failure["error"] is True
    assert failure["conversation_id"] == "c-1"


class _CheckpointingGatedGraph(_GatedGraph):
    """Checkpoints each turn on its own thread; with ``archive``, stores a tool result in the turn's artifact scope."""

    def __init__(self, archive=False):
        super().__init__()
        self.archive = archive
        self.checkpoints = {}
        self.scope = self.handle = None

    async def ainvoke(self, inputs, config):
        configurable = config["configurable"]
        self.running.set()
        await self.release.wait()
        if self.archive:
            self.scope = configurable["artifact_scope"]
            self.handle = configurable["artifact_store"].put(self.scope, "oversized tool result", {})
        thread_id = configurable["thread_id"]
        answer = {"role": "assistant", "content": "done", "metadata": {"message_id": f"{thread_id}-answer"}}
        messages = self.checkpoints.setdefault(thread_id, [])
        messages += [{"role": "user", "content": inputs["user_message"], "metadata": {}}, answer]
        return {"messages": list(messages), "metadata": {}, "kb_results": []}

    async def aget_state(self, cfg):
        return SimpleNamespace(values={"messages": self.checkpoints.get(cfg["configurable"]["thread_id"], [])})


# How a tab leaves conversation "a" (the frames it sends), and where that leaves it.
_SWITCHES = {
    "load": ([{"type": "conversation_load", "conversation_id": "b"}], "b"),
    "new": ([{"type": "conversation_new"}], None),
    "delete": ([{"type": "conversation_delete", "conversation_id": "a"}], None),
    "load_and_back": (
        [{"type": "conversation_load", "conversation_id": "b"}, {"type": "conversation_load", "conversation_id": "a"}],
        "a",
    ),
}


async def _switch_mid_turn(graph, switch):
    """Run a turn on conversation "a" and leave it as ``switch`` says while the turn runs.

    Returns the frames sent, the tab's session, the conversation store, and whether the artifact scope the turn
    archived with is still active once the loop has ended (``None`` if it archived nothing).
    """
    config = ChatConfig().model_copy(update={"conversation_persistence_enabled": True, "require_tool_auth": False})
    manager = ChatSessionManager(config)
    store = SQLiteConversationStore(db_path=":memory:")
    await store.open()
    for conversation_id in ("a", "b"):
        await store.create_conversation(conversation_id, "alice")
    handler = WebSocketChatHandler(session_manager=manager, config=config, chat_graph=graph, conversation_store=store)
    ws = _QueueSocket()
    await manager.create_session(ws, user_id="alice", is_authenticated=True)
    session = await manager.get_session(ws)
    session.mark_verified()
    loop = asyncio.create_task(handler._message_loop(ws))
    try:
        await ws.inbox.put({"type": "conversation_load", "conversation_id": "a"})
        await ws.inbox.put({"type": "chat", "message": "analyse"})
        await asyncio.wait_for(graph.running.wait(), 2)

        frames, after = _SWITCHES[switch]
        for frame in frames:
            await ws.inbox.put(frame)
        loads = 1 + sum(frame["type"] == "conversation_load" for frame in frames)
        deletes = any(frame["type"] == "conversation_delete" for frame in frames)
        await _until(
            lambda: ws.types().count("conversation_loaded") == loads
            and ("conversation_deleted" in ws.types()) == deletes
            and session.metadata["conversation_id"] == after
        )

        graph.release.set()
        await _until(lambda: "ai_response" in ws.types())
        await ws.inbox.put(None)
        await asyncio.wait_for(loop, 2)

        scope_active = None
        if graph.scope is not None:
            try:
                scope_active = manager.artifact_store.contains(graph.scope, graph.handle)
            except ArtifactError:
                scope_active = False
        return ws.sent, session, store, scope_active
    finally:
        if not loop.done():
            loop.cancel()
        await handler.shutdown()


@pytest.mark.parametrize("switch", sorted(_SWITCHES))
async def test_leaving_the_conversation_mid_turn_keeps_the_answer_on_the_turns_conversation(switch):
    graph = _CheckpointingGatedGraph()
    sent, session, store, _ = await _switch_mid_turn(graph, switch)
    try:
        answer = next(m for m in sent if m["type"] == "ai_response")
        assert answer["conversation_id"] == "a"
        assert not answer.get("error")
        # The turn never moves the tab back, nor writes into the conversation it moved to.
        assert session.metadata["conversation_id"] == _SWITCHES[switch][1]
        assert list(graph.checkpoints) == ["a"]
        assert (await store.get_conversation("b"))["message_count"] == 0
        recorded = await store.get_conversation("a")
        assert recorded is None if switch == "delete" else recorded["message_count"] == 1
    finally:
        await store.close()


@pytest.mark.parametrize("switch, scope_kept", [("load", False), ("new", False), ("load_and_back", True)])
async def test_leaving_the_conversation_mid_turn_does_not_fail_a_turn_that_archives_a_tool_result(switch, scope_kept):
    sent, _, store, scope_active = await _switch_mid_turn(_CheckpointingGatedGraph(archive=True), switch)
    try:
        answer = next(m for m in sent if m["type"] == "ai_response")
        assert not answer.get("error"), answer["message"]
        # Revoked once the turn ends, unless the tab is back on the turn's conversation.
        assert scope_active is scope_kept
    finally:
        await store.close()


async def test_deleting_the_conversation_mid_turn_still_stops_a_turn_that_archives_a_tool_result():
    sent, _, store, _ = await _switch_mid_turn(_CheckpointingGatedGraph(archive=True), "delete")
    try:
        answer = next(m for m in sent if m["type"] == "ai_response")
        assert answer["error"] is True
        assert "Artifact scope is unavailable" in answer["message"]
    finally:
        await store.close()


# XMGPLAT-12310: replies for different conversations of one tab run in parallel.


class _ParallelGraph(_CheckpointingGatedGraph):
    """Each thread's turn waits on its own gate, archiving a tool result before it and reading it back after.

    ``outcomes`` records per thread whether its artifact scope still worked after the gate (``"ok"``) or had been
    revoked (``"revoked"``, which also fails the turn).
    """

    def __init__(self):
        super().__init__(archive=True)
        self.gates = {}
        self.outcomes = {}

    def gate(self, thread_id):
        return self.gates.setdefault(thread_id, (asyncio.Event(), asyncio.Event()))

    async def ainvoke(self, inputs, config):
        configurable = config["configurable"]
        thread_id = configurable["thread_id"]
        running, release = self.gate(thread_id)
        await configurable["on_progress"]({"type": "typing", "message": f"Calling {thread_id}... (1/1)"})
        store, scope = configurable["artifact_store"], configurable["artifact_scope"]
        handle = store.put(scope, f"oversized result of {thread_id}", {})
        running.set()
        await release.wait()
        try:
            assert store.contains(scope, handle)
            store.put(scope, f"another oversized result of {thread_id}", {})
        except ArtifactError:
            self.outcomes[thread_id] = "revoked"
            raise
        self.outcomes[thread_id] = "ok"
        answer = {"role": "assistant", "content": "done", "metadata": {"message_id": f"{thread_id}-answer"}}
        messages = self.checkpoints.setdefault(thread_id, [])
        messages += [{"role": "user", "content": inputs["user_message"], "metadata": {}}, answer]
        return {"messages": list(messages), "metadata": {}, "kb_results": []}


class _AliceTabs:
    """Signed-in tabs of alice, each running its own message loop, with conversations a-d in the store."""

    def __init__(self, graph, **config):
        self.graph = graph
        self.config = ChatConfig().model_copy(
            update={"conversation_persistence_enabled": True, "require_tool_auth": False, **config}
        )
        self.manager = ChatSessionManager(self.config)
        self.store = SQLiteConversationStore(db_path=":memory:")
        self.handler = WebSocketChatHandler(
            session_manager=self.manager, config=self.config, chat_graph=graph, conversation_store=self.store
        )
        self.loops = []

    async def __aenter__(self):
        await self.store.open()
        for conversation_id in "abcd":
            await self.store.create_conversation(conversation_id, "alice")
        return self

    async def __aexit__(self, *exc):
        for gate in self.graph.gates.values():
            gate[1].set()
        for loop in self.loops:
            if not loop.done():
                loop.cancel()
        await asyncio.gather(*self.loops, return_exceptions=True)
        await self.handler.shutdown()
        await self.store.close()

    async def connect(self):
        ws = _QueueSocket()
        await self.manager.create_session(ws, user_id="alice", is_authenticated=True)
        (await self.manager.get_session(ws)).mark_verified()
        self.loops.append(asyncio.create_task(self.handler._message_loop(ws)))
        return ws

    async def open(self, ws, conversation_id):
        loads = ws.types().count("conversation_loaded")
        await ws.inbox.put({"type": "conversation_load", "conversation_id": conversation_id})
        await _until(lambda: ws.types().count("conversation_loaded") == loads + 1)

    async def chat_in(self, ws, conversation_id):
        """Open ``conversation_id`` and start a reply there; returns once its graph runs."""
        await self.open(ws, conversation_id)
        await ws.inbox.put({"type": "chat", "message": f"analyse {conversation_id}"})
        await asyncio.wait_for(self.graph.gate(conversation_id)[0].wait(), 2)

    async def finish(self, ws, conversation_id):
        self.graph.gate(conversation_id)[1].set()
        await _until(lambda: _answer(ws, conversation_id) is not None)
        return _answer(ws, conversation_id)


def _answer(ws, conversation_id):
    return next(
        (m for m in ws.sent if m["type"] == "ai_response" and m.get("conversation_id") == conversation_id), None
    )


async def test_a_chat_in_another_conversation_runs_in_parallel_and_each_reply_stays_in_its_conversation():
    async with _AliceTabs(_ParallelGraph()) as tabs:
        ws = await tabs.connect()
        await tabs.chat_in(ws, "a")
        await tabs.chat_in(ws, "b")

        # The later reply finishes first; neither disturbs the other's artifacts.
        assert not (await tabs.finish(ws, "b")).get("error")
        assert not (await tabs.finish(ws, "a")).get("error")
        assert tabs.graph.outcomes == {"a": "ok", "b": "ok"}
        assert "error" not in ws.types()

        progress = [(m["message"], m["conversation_id"]) for m in ws.sent if m["type"] == "typing"]
        assert ("Calling a... (1/1)", "a") in progress and ("Calling b... (1/1)", "b") in progress
        assert all(cid in ("a", "b") for _, cid in progress)
        for conversation_id in "ab":
            assert (await tabs.store.get_conversation(conversation_id))["message_count"] == 1
        # The tab stays where the user left it.
        assert (await tabs.manager.get_session(ws)).metadata["conversation_id"] == "b"


async def test_a_reply_finishing_elsewhere_keeps_its_feedback_cache_for_when_the_tab_returns():
    async with _AliceTabs(_ParallelGraph()) as tabs:
        ws = await tabs.connect()
        await tabs.chat_in(ws, "a")
        await tabs.chat_in(ws, "b")
        await tabs.finish(ws, "a")
        session = await tabs.manager.get_session(ws)
        assert "a-answer" in session.metadata["feedback_meta"]

        await tabs.open(ws, "a")
        assert list(session.metadata["feedback_meta"]) == ["a-answer"]


async def test_a_chat_in_a_conversation_whose_reply_runs_is_refused_after_switching_back():
    async with _AliceTabs(_ParallelGraph()) as tabs:
        ws = await tabs.connect()
        await tabs.chat_in(ws, "a")
        await tabs.open(ws, "b")
        await tabs.open(ws, "a")
        await ws.inbox.put({"type": "chat", "message": "again"})
        await _until(lambda: "error" in ws.types())

        refusal = next(m for m in ws.sent if m["type"] == "error")
        assert (refusal["code"], refusal["conversation_id"]) == ("reply_in_progress", "a")
        assert not (await tabs.finish(ws, "a")).get("error")
        assert len(tabs.graph.checkpoints["a"]) == 2


async def test_deleting_one_conversation_stops_only_its_reply():
    async with _AliceTabs(_ParallelGraph()) as tabs:
        ws = await tabs.connect()
        await tabs.chat_in(ws, "a")
        await tabs.chat_in(ws, "b")
        await ws.inbox.put({"type": "conversation_delete", "conversation_id": "a"})
        await _until(lambda: "conversation_deleted" in ws.types())

        failed = await tabs.finish(ws, "a")
        assert failed["error"] is True and "Artifact scope is unavailable" in failed["message"]
        assert not (await tabs.finish(ws, "b")).get("error")
        assert tabs.graph.outcomes == {"a": "revoked", "b": "ok"}


@pytest.mark.parametrize("change", ["logout", "switch_user"])
async def test_signing_out_or_in_as_someone_else_revokes_every_running_reply_at_once(change):
    async with _AliceTabs(_ParallelGraph()) as tabs:
        ws = await tabs.connect()
        await tabs.chat_in(ws, "a")
        await tabs.chat_in(ws, "b")
        if change == "logout":
            await ws.inbox.put({"type": "logout"})
            await _until(lambda: "logout_success" in ws.types())
        else:
            tabs.handler.sso_session_store = MagicMock()
            bob = {
                "user_id": "bob",
                "credentials": MagicMock(),
                "auth_handler": MagicMock(),
                "metadata": {},
                "display_name": "bob",
            }
            tabs.handler._validate_sso_token_and_extract_user = AsyncMock(return_value=bob)
            await ws.inbox.put({"type": "auth", "auth_type": "sso", "session_token": "bobs-token"})
            await _until(lambda: "auth_configured" in ws.types())

        for conversation_id in "ab":
            tabs.graph.gate(conversation_id)[1].set()
        await _until(lambda: len(tabs.graph.outcomes) == 2)
        assert tabs.graph.outcomes == {"a": "revoked", "b": "revoked"}


async def test_six_replies_run_in_one_tab_and_a_seventh_waits_until_one_finishes():
    async with _AliceTabs(_ParallelGraph()) as tabs:
        for conversation_id in "efg":
            await tabs.store.create_conversation(conversation_id, "alice")
        ws = await tabs.connect()
        for conversation_id in "abcdef":
            await tabs.chat_in(ws, conversation_id)
        await tabs.open(ws, "g")
        await ws.inbox.put({"type": "chat", "message": "one too many"})
        await _until(lambda: "error" in ws.types())

        refusal = next(m for m in ws.sent if m["type"] == "error")
        assert (refusal["code"], refusal["conversation_id"]) == ("parallel_reply_limit", "g")
        assert refusal["message"].startswith("You already have 6 replies running.")
        assert "g" not in tabs.graph.gates

        await tabs.finish(ws, "a")
        await ws.inbox.put({"type": "chat", "message": "now it fits"})
        await asyncio.wait_for(tabs.graph.gate("g")[0].wait(), 2)


async def test_the_parallel_reply_limit_counts_running_replies_not_tabs():
    async with _AliceTabs(_ParallelGraph(), max_parallel_replies_per_user=2) as tabs:
        first, second, idle = await tabs.connect(), await tabs.connect(), await tabs.connect()
        await tabs.chat_in(first, "a")
        await tabs.chat_in(second, "b")
        await tabs.open(idle, "c")
        await idle.inbox.put({"type": "chat", "message": "one too many"})
        await _until(lambda: "error" in idle.types())

        refusal = next(m for m in idle.sent if m["type"] == "error")
        assert refusal["code"] == "parallel_reply_limit"
        assert refusal["message"].startswith("You already have 2 replies running.")
        assert "c" not in tabs.graph.gates

        await tabs.finish(first, "a")
        await idle.inbox.put({"type": "chat", "message": "now it fits"})
        await asyncio.wait_for(tabs.graph.gate("c")[0].wait(), 2)


async def test_a_chat_into_another_tabs_running_reply_at_the_limit_is_refused_and_replayed_that_reply():
    async with _AliceTabs(_ParallelGraph(), max_parallel_replies_per_user=2) as tabs:
        first, second = await tabs.connect(), await tabs.connect()
        await tabs.chat_in(first, "a")
        await tabs.chat_in(first, "b")
        await tabs.open(second, "a")
        sent_before = len(second.sent)
        await second.inbox.put({"type": "chat", "message": "me too"})
        await _until(lambda: "error" in second.types()[sent_before:])

        reply = second.sent[sent_before:]
        assert (reply[0]["type"], reply[0]["code"], reply[0]["conversation_id"]) == ("error", "reply_in_progress", "a")
        assert [m["type"] for m in reply[1:2]] == ["turn_started"]


async def test_a_users_reply_accounting_is_dropped_once_their_replies_end():
    async with _AliceTabs(_ParallelGraph()) as tabs:
        ws = await tabs.connect()
        await tabs.chat_in(ws, "a")
        assert set(tabs.handler._user_replies) == {"alice"}

        await tabs.finish(ws, "a")
        await _until(lambda: not tabs.handler._user_replies)


async def test_a_reply_whose_conversation_could_not_be_created_still_blocks_a_second_chat():
    async with _AliceTabs(_ParallelGraph()) as tabs:
        tabs.handler._create_conversation = AsyncMock(return_value=None)
        ws = await tabs.connect()
        session_id = (await tabs.manager.get_session(ws)).session_id
        await ws.inbox.put({"type": "chat", "message": "first"})
        await asyncio.wait_for(tabs.graph.gate(session_id)[0].wait(), 2)
        await ws.inbox.put({"type": "chat", "message": "second"})
        await _until(lambda: "error" in ws.types())

        refusal = next(m for m in ws.sent if m["type"] == "error")
        assert (refusal["code"], refusal["conversation_id"]) == ("reply_in_progress", None)
        assert tabs.handler._create_conversation.await_count == 1


async def test_the_sender_of_a_new_conversations_first_chat_is_sent_its_initial_progress_with_the_new_id():
    async with _AliceTabs(_ParallelGraph()) as tabs:
        ws = await tabs.connect()
        await ws.inbox.put({"type": "chat", "message": "hello"})
        await _until(lambda: any(m["message"].startswith("Calling") for m in ws.sent if m["type"] == "typing"))

        typing = [(m["message"], m["conversation_id"]) for m in ws.sent if m["type"] == "typing"]
        created = typing[-1][1]
        assert created is not None
        assert typing == [
            (_THINKING_MESSAGE, None),
            (_THINKING_MESSAGE, created),
            (f"Calling {created}... (1/1)", created),
        ]
