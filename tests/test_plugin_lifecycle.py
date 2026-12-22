"""Unit tests for AutoLangChatPlugin.startup()/shutdown() idempotency.

These tests build a minimal AutoLangChatPlugin instance without running
__init__ (which requires a full FastAPI app, validated ChatConfig, and
real AWS/DB dependencies). Only the attributes touched by startup()/
shutdown() are set, and the checkpointer open/close/purge functions are
patched so no real connection pool is opened.
"""

import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

# Other test modules in this suite use a stub-package import helper
# (``tests._autolangchat_imports.load_module``) that temporarily replaces
# ``autolangchat``/``autolangchat.db`` (among others) with bare stub packages
# in ``sys.modules`` while loading a single submodule in isolation. On some
# collection orders those stubs are left behind instead of being restored to
# the real package, so a later plain
# ``from autolangchat.plugin import ...`` here can pick up the stub and fail
# with ImportError. Already-real submodules (e.g. ``autolangchat.graph.graph``)
# are untouched and get reused as-is, so this doesn't create duplicate class
# objects for anything else.
from ._autolangchat_imports import clear_stale_stub_modules  # noqa: E402

clear_stale_stub_modules()

import autolangchat.graph.checkpointer as checkpointer_module  # noqa: E402
from autolangchat.plugin import AutoLangChatPlugin  # noqa: E402


def _make_plugin(**overrides) -> AutoLangChatPlugin:
    """Build a bare AutoLangChatPlugin with just the lifecycle-relevant attributes set."""
    plugin = object.__new__(AutoLangChatPlugin)
    plugin._started = False
    plugin._startup_lock = asyncio.Lock()
    plugin._credibility_decay_task = None
    plugin._embedding_sets = None
    plugin._embedding_sets_task = None
    plugin._kb_store = None
    plugin._kb_needs_population = False
    plugin._feedback_store = None
    plugin._token_usage_store = None
    plugin._conversation_store = None
    plugin._conversation_store_open_failed = False
    plugin._user_settings_store = None
    plugin._skill_store = None
    plugin._skill_service = None
    plugin._preset_prompts = []
    plugin._preset_variables = []
    plugin._mcp_session_manager = None
    plugin._mcp_exit_stack = None
    plugin.config = SimpleNamespace(
        checkpoint_ttl_seconds=3600,
        kb_credibility_decay_enabled=False,
        kb_allow_empty=True,
        mcp_enabled=False,
    )
    plugin.chat_graph = SimpleNamespace(
        checkpointer=MagicMock(name="checkpointer"), aget_state=AsyncMock(return_value=None)
    )
    plugin.websocket_handler = SimpleNamespace(shutdown=AsyncMock(), feedback_store=None)
    plugin.tool_manager = SimpleNamespace(shutdown=AsyncMock())
    for key, value in overrides.items():
        setattr(plugin, key, value)
    return plugin


@pytest.fixture(autouse=True)
def patch_checkpointer(monkeypatch):
    """Patch checkpointer open/close/purge so no real DB pool is touched."""
    mocks = SimpleNamespace(
        open=AsyncMock(),
        close=AsyncMock(),
        purge=AsyncMock(return_value=[]),
    )
    monkeypatch.setattr(checkpointer_module, "open_checkpointer", mocks.open)
    monkeypatch.setattr(checkpointer_module, "close_checkpointer", mocks.close)
    monkeypatch.setattr(checkpointer_module, "purge_expired_checkpoints", mocks.purge)
    return mocks


async def _cancel_new_tasks(before):
    """Cancel any asyncio tasks spawned during a test (e.g. the expiry-sweep loop)."""
    for task in asyncio.all_tasks() - before:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


async def test_startup_is_idempotent(patch_checkpointer):
    plugin = _make_plugin()
    before = asyncio.all_tasks()

    await plugin.startup()
    await plugin.startup()
    await plugin.startup()

    assert plugin._started is True
    assert patch_checkpointer.open.await_count == 1

    await _cancel_new_tasks(before)


async def test_startup_does_not_double_schedule_background_tasks(patch_checkpointer):
    plugin = _make_plugin()
    before = asyncio.all_tasks()

    await plugin.startup()
    tasks_after_first = asyncio.all_tasks() - before
    await plugin.startup()
    tasks_after_second = asyncio.all_tasks() - before

    assert tasks_after_first == tasks_after_second

    await _cancel_new_tasks(before)


async def test_concurrent_startup_only_runs_once(patch_checkpointer):
    plugin = _make_plugin()
    before = asyncio.all_tasks()

    await asyncio.gather(plugin.startup(), plugin.startup(), plugin.startup())

    assert plugin._started is True
    assert patch_checkpointer.open.await_count == 1

    await _cancel_new_tasks(before)


async def test_startup_does_not_rerun_kb_population(monkeypatch, patch_checkpointer):
    import autolangchat.commands.kb as kb_module

    kb_populate_mock = AsyncMock(return_value=True)
    monkeypatch.setattr(kb_module, "kb_populate", kb_populate_mock)

    plugin = _make_plugin(_kb_needs_population=True)
    plugin.config.kb_sources_config = "sources.yml"
    plugin.config.kb_database_path = "kb.db"
    before = asyncio.all_tasks()

    await plugin.startup()
    await plugin.startup()

    assert kb_populate_mock.await_count == 1

    await _cancel_new_tasks(before)


async def test_shutdown_before_startup_is_a_noop():
    plugin = _make_plugin()

    await plugin.shutdown()

    assert plugin._started is False
    plugin.websocket_handler.shutdown.assert_not_awaited()
    plugin.tool_manager.shutdown.assert_not_awaited()


async def test_shutdown_is_idempotent(patch_checkpointer):
    plugin = _make_plugin()
    before = asyncio.all_tasks()
    await plugin.startup()

    await plugin.shutdown()
    await plugin.shutdown()
    await plugin.shutdown()

    assert plugin._started is False
    assert patch_checkpointer.close.await_count == 1
    plugin.websocket_handler.shutdown.assert_awaited_once()
    plugin.tool_manager.shutdown.assert_awaited_once()

    await _cancel_new_tasks(before)


async def test_startup_after_shutdown_restarts(patch_checkpointer):
    plugin = _make_plugin()
    before = asyncio.all_tasks()

    await plugin.startup()
    await plugin.shutdown()
    await plugin.startup()

    assert plugin._started is True
    assert patch_checkpointer.open.await_count == 2
    assert patch_checkpointer.close.await_count == 1

    await _cancel_new_tasks(before)


# ---------------------------------------------------------------------------
# MCP session manager lifecycle
# ---------------------------------------------------------------------------


def _make_fake_mcp_session_manager():
    """A fake StreamableHTTPSessionManager-like object tracking run() enter/exit."""
    from contextlib import asynccontextmanager

    state = SimpleNamespace(entered=False, exited=False)

    @asynccontextmanager
    async def run():
        state.entered = True
        try:
            yield
        finally:
            state.exited = True

    return SimpleNamespace(run=run, _state=state)


async def test_startup_enters_mcp_session_manager_when_enabled(patch_checkpointer):
    session_manager = _make_fake_mcp_session_manager()
    plugin = _make_plugin(_mcp_session_manager=session_manager)
    plugin.config.mcp_enabled = True
    before = asyncio.all_tasks()

    await plugin.startup()

    assert session_manager._state.entered is True
    assert session_manager._state.exited is False
    assert plugin._mcp_exit_stack is not None

    await _cancel_new_tasks(before)
    await plugin.shutdown()


async def test_shutdown_exits_mcp_session_manager_when_enabled(patch_checkpointer):
    session_manager = _make_fake_mcp_session_manager()
    plugin = _make_plugin(_mcp_session_manager=session_manager)
    plugin.config.mcp_enabled = True
    before = asyncio.all_tasks()
    await plugin.startup()

    await plugin.shutdown()

    assert session_manager._state.exited is True
    assert plugin._mcp_exit_stack is None

    await _cancel_new_tasks(before)


async def test_mcp_session_manager_not_entered_when_disabled(patch_checkpointer):
    session_manager = _make_fake_mcp_session_manager()
    plugin = _make_plugin(_mcp_session_manager=session_manager)
    before = asyncio.all_tasks()

    await plugin.startup()

    assert session_manager._state.entered is False
    assert plugin._mcp_exit_stack is None

    await _cancel_new_tasks(before)
    await plugin.shutdown()


# ---------------------------------------------------------------------------
# Conversation persistence: MemorySaver degraded-mode warning
# ---------------------------------------------------------------------------


async def test_startup_warns_when_memory_saver_and_conversation_persistence_enabled(patch_checkpointer, caplog):
    conversation_store = MagicMock()
    conversation_store.open = AsyncMock()
    plugin = _make_plugin(_conversation_store=conversation_store)
    plugin.config.conversation_persistence_enabled = True
    # A plain MagicMock checkpointer is not an AsyncPostgresSaver instance —
    # stands in for the default MemorySaver.
    plugin.chat_graph = SimpleNamespace(checkpointer=MagicMock(name="memory_saver"))
    plugin.websocket_handler.conversation_store = conversation_store
    before = asyncio.all_tasks()

    with caplog.at_level(logging.WARNING, logger="autolangchat.plugin"):
        await plugin.startup()

    assert any("not AsyncPostgresSaver" in r.message for r in caplog.records)
    assert plugin._started is True  # degraded-mode warning must not block startup

    await plugin.shutdown()
    await _cancel_new_tasks(before)


async def test_startup_does_not_warn_when_checkpointer_is_async_postgres_saver(patch_checkpointer, caplog):
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

    conversation_store = MagicMock()
    conversation_store.open = AsyncMock()
    plugin = _make_plugin(_conversation_store=conversation_store)
    plugin.config.conversation_persistence_enabled = True
    plugin.chat_graph = SimpleNamespace(checkpointer=MagicMock(spec=AsyncPostgresSaver))
    plugin.websocket_handler.conversation_store = conversation_store
    before = asyncio.all_tasks()

    with caplog.at_level(logging.WARNING, logger="autolangchat.plugin"):
        await plugin.startup()

    assert not any("not AsyncPostgresSaver" in r.message for r in caplog.records)
    assert plugin._started is True

    await plugin.shutdown()
    await _cancel_new_tasks(before)


async def test_startup_does_not_warn_when_conversation_store_not_configured(patch_checkpointer, caplog):
    # _conversation_store defaults to None in _make_plugin — even if the
    # config flag were somehow True, there's no store to have degraded.
    plugin = _make_plugin()
    plugin.config.conversation_persistence_enabled = True
    before = asyncio.all_tasks()

    with caplog.at_level(logging.WARNING, logger="autolangchat.plugin"):
        await plugin.startup()

    assert not any("not AsyncPostgresSaver" in r.message for r in caplog.records)

    await plugin.shutdown()
    await _cancel_new_tasks(before)


async def test_startup_does_not_warn_when_conversation_persistence_disabled(patch_checkpointer, caplog):
    conversation_store = MagicMock()
    conversation_store.open = AsyncMock()
    plugin = _make_plugin(_conversation_store=conversation_store)
    plugin.config.conversation_persistence_enabled = False
    plugin.chat_graph = SimpleNamespace(checkpointer=MagicMock(name="memory_saver"))
    plugin.websocket_handler.conversation_store = conversation_store
    before = asyncio.all_tasks()

    with caplog.at_level(logging.WARNING, logger="autolangchat.plugin"):
        await plugin.startup()

    assert not any("not AsyncPostgresSaver" in r.message for r in caplog.records)

    await plugin.shutdown()
    await _cancel_new_tasks(before)


# ---------------------------------------------------------------------------
# Checkpoint TTL sweep: conversation-row cleanup (XMGPLAT-11388)
# ---------------------------------------------------------------------------


async def test_purge_conversations_for_threads_deletes_each_purged_id():
    conversation_store = MagicMock()
    conversation_store.delete_conversation = AsyncMock()
    plugin = _make_plugin(_conversation_store=conversation_store)
    plugin.config.conversation_persistence_enabled = True

    await plugin._purge_conversations_for_threads(["conv-1", "conv-2"])

    conversation_store.delete_conversation.assert_any_await("conv-1")
    conversation_store.delete_conversation.assert_any_await("conv-2")
    assert conversation_store.delete_conversation.await_count == 2


async def test_purge_conversations_for_threads_already_deleted_is_not_an_error():
    # delete_conversation is idempotent by contract — a missing row is a
    # silent no-op, not an exception, so nothing here should be caught/logged.
    conversation_store = MagicMock()
    conversation_store.delete_conversation = AsyncMock(return_value=None)
    plugin = _make_plugin(_conversation_store=conversation_store)
    plugin.config.conversation_persistence_enabled = True

    await plugin._purge_conversations_for_threads(["already-gone"])

    conversation_store.delete_conversation.assert_awaited_once_with("already-gone")


async def test_purge_conversations_for_threads_isolates_per_id_failures(caplog):
    conversation_store = MagicMock()
    conversation_store.delete_conversation = AsyncMock(side_effect=[RuntimeError("boom"), None])
    plugin = _make_plugin(_conversation_store=conversation_store)
    plugin.config.conversation_persistence_enabled = True

    with caplog.at_level(logging.ERROR, logger="autolangchat.plugin"):
        await plugin._purge_conversations_for_threads(["conv-fails", "conv-ok"])

    assert conversation_store.delete_conversation.await_count == 2
    assert any("Failed to delete conversation row" in r.message for r in caplog.records)


async def test_purge_conversations_for_threads_noop_when_persistence_disabled():
    conversation_store = MagicMock()
    conversation_store.delete_conversation = AsyncMock()
    plugin = _make_plugin(_conversation_store=conversation_store)
    plugin.config.conversation_persistence_enabled = False

    await plugin._purge_conversations_for_threads(["conv-1"])

    conversation_store.delete_conversation.assert_not_awaited()


async def test_purge_conversations_for_threads_noop_when_no_store_configured():
    plugin = _make_plugin(_conversation_store=None)
    plugin.config.conversation_persistence_enabled = True

    # Should not raise even with no store to call delete_conversation on.
    await plugin._purge_conversations_for_threads(["conv-1"])


async def test_purge_conversations_for_threads_skips_delete_when_checkpoint_recreated():
    # Simulates a thread becoming active again (a fresh turn writes a new
    # checkpoint) in the gap between the sweep purging it and this cleanup
    # step running — the conversation row must not be deleted out from
    # under it.
    conversation_store = MagicMock()
    conversation_store.delete_conversation = AsyncMock()
    plugin = _make_plugin(_conversation_store=conversation_store)
    plugin.config.conversation_persistence_enabled = True
    recreated_state = SimpleNamespace(values={"messages": ["a fresh turn"]})
    plugin.chat_graph.aget_state = AsyncMock(
        side_effect=lambda cfg: recreated_state if cfg["configurable"]["thread_id"] == "conv-active" else None
    )

    await plugin._purge_conversations_for_threads(["conv-active", "conv-truly-expired"])

    conversation_store.delete_conversation.assert_awaited_once_with("conv-truly-expired")


async def test_purge_conversations_for_threads_state_check_failure_does_not_log_as_delete_failure(caplog):
    # If aget_state() itself raises (e.g. a transient checkpointer error),
    # delete_conversation() must never be attempted for that thread_id, and
    # the log message must say so distinctly rather than implying the
    # delete itself failed.
    conversation_store = MagicMock()
    conversation_store.delete_conversation = AsyncMock()
    plugin = _make_plugin(_conversation_store=conversation_store)
    plugin.config.conversation_persistence_enabled = True
    plugin.chat_graph.aget_state = AsyncMock(side_effect=RuntimeError("checkpointer unavailable"))

    with caplog.at_level(logging.ERROR, logger="autolangchat.plugin"):
        await plugin._purge_conversations_for_threads(["conv-1"])

    conversation_store.delete_conversation.assert_not_awaited()
    assert any("Failed to re-check checkpoint state" in r.message for r in caplog.records)
    assert not any("Failed to delete conversation row" in r.message for r in caplog.records)


async def test_startup_skips_sweep_when_conversation_store_failed_to_open(patch_checkpointer, caplog):
    plugin = _make_plugin(_conversation_store_open_failed=True)
    plugin.config.conversation_persistence_enabled = True
    before = asyncio.all_tasks()

    with caplog.at_level(logging.WARNING, logger="autolangchat.plugin"):
        await plugin.startup()

    # No expiry-sweep task spawned: purging checkpoints with no way to clean
    # up their conversation rows would orphan them permanently.
    assert asyncio.all_tasks() - before == set()
    assert not patch_checkpointer.purge.await_count
    assert any("Skipping checkpoint TTL sweep" in r.message for r in caplog.records)

    await plugin.shutdown()


async def test_startup_runs_sweep_normally_when_store_never_configured(patch_checkpointer):
    # _conversation_store_open_failed=False (never attempted to open, e.g.
    # persistence disabled) must not be confused with "failed to open".
    plugin = _make_plugin()
    plugin.config.conversation_persistence_enabled = False
    before = asyncio.all_tasks()

    await plugin.startup()

    assert len(asyncio.all_tasks() - before) == 1

    await _cancel_new_tasks(before)
    await plugin.shutdown()


async def test_expiry_loop_deletes_conversations_for_purged_threads(patch_checkpointer):
    """End-to-end handoff: the sweep loop's purge() result actually reaches
    _purge_conversations_for_threads(), not just the standalone helper call
    tested above in isolation."""
    conversation_store = MagicMock()
    conversation_store.open = AsyncMock()
    conversation_store.delete_conversation = AsyncMock()
    plugin = _make_plugin(_conversation_store=conversation_store)
    plugin.config.conversation_persistence_enabled = True
    # Tiny TTL -> tiny _PURGE_INTERVAL (min(ttl, 6h)) so the loop's first
    # sleep resolves almost immediately instead of waiting hours.
    plugin.config.checkpoint_ttl_seconds = 0.01
    patch_checkpointer.purge.return_value = ["conv-1", "conv-2"]
    before = asyncio.all_tasks()

    await plugin.startup()
    # Give the background loop a chance to run past its first sleep+purge.
    await asyncio.sleep(0.2)

    conversation_store.delete_conversation.assert_any_await("conv-1")
    conversation_store.delete_conversation.assert_any_await("conv-2")

    await _cancel_new_tasks(before)
    await plugin.shutdown()


def _fake_skill_store(**method_overrides):
    return SimpleNamespace(
        open=AsyncMock(),
        close=AsyncMock(),
        **method_overrides,
    )


async def test_startup_opens_and_shutdown_closes_skill_store(patch_checkpointer):
    store = _fake_skill_store()
    plugin = _make_plugin(_skill_store=store)
    before = asyncio.all_tasks()

    await plugin.startup()
    await plugin.startup()  # idempotent: must not reopen

    store.open.assert_awaited_once()
    assert plugin._skill_store is store

    await _cancel_new_tasks(before)
    await plugin.shutdown()

    store.close.assert_awaited_once()
    assert plugin._skill_store is None


async def test_startup_disables_skills_when_store_fails_to_open(patch_checkpointer, caplog):
    store = _fake_skill_store()
    store.open.side_effect = RuntimeError("db down")
    plugin = _make_plugin(_skill_store=store)
    before = asyncio.all_tasks()

    with caplog.at_level(logging.ERROR, logger="autolangchat.plugin"):
        await plugin.startup()

    # Chat still starts; the half-opened store is closed and skills are off.
    assert plugin._started is True
    store.close.assert_awaited_once()
    assert plugin._skill_store is None
    assert any("Failed to open SkillStore" in r.message for r in caplog.records)

    await _cancel_new_tasks(before)
    await plugin.shutdown()
