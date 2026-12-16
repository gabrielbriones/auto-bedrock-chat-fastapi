"""XMGPLAT-12425 -- conversation history replayed on another provider."""

from __future__ import annotations

import uuid
from unittest.mock import AsyncMock, MagicMock

import pytest
from langchain_aws.chat_models.bedrock_converse import _messages_to_bedrock
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.tools import StructuredTool

from autolangchat.config import ChatConfig
from autolangchat.graph.graph import build_chat_graph
from autolangchat.graph.nodes.llm_call import _prepare_lc_messages
from autolangchat.providers.history import sanitize_history_for_provider

from .fake_openai_server import FakeOpenAIServer, Reply
from .multi_provider import BEDROCK, LOCAL, QWEN, SONNET, install_providers

RECOVERED_ID = "recovered-0b6f5c2e-6a51-4a5e-9f4f-1d2c3b4a5e6f"  # 46 characters: too long for OpenAI
BEDROCK_ID = "tooluse_Abc123XyZ"


@pytest.fixture(autouse=True)
def _providers(monkeypatch):
    yield from install_providers(monkeypatch)


def _history(model_id: str, tool_call_id: str = BEDROCK_ID) -> list[dict]:
    return [
        {"role": "system", "content": "You are helpful."},
        {"role": "user", "content": "List the jobs"},
        {
            "role": "assistant",
            "content": [
                {"type": "reasoning_content", "reasoning_content": {"text": "thinking"}},
                {"type": "text", "text": "Let me look."},
                {"cachePoint": {"type": "default"}},
            ],
            "tool_calls": [
                {
                    "name": "list_jobs",
                    "args": '{"status": "done"}',
                    "id": tool_call_id,
                    "type": "tool_call",
                    "provider_specific": {"trace": "x"},
                }
            ],
            "metadata": {"model_id": model_id},
        },
        {
            "role": "tool",
            "content": "",
            "tool_results": [
                {"tool_call_id": tool_call_id, "name": "list_jobs", "result": "[1, 2]", "bedrock_status": "success"}
            ],
        },
        {"role": "assistant", "content": "Two jobs.", "tool_calls": [], "metadata": {"model_id": model_id}},
        {"role": "user", "content": "And now?"},
    ]


class TestSanitizeHistory:
    def test_history_of_the_same_provider_is_returned_unchanged(self):
        history = _history(SONNET)
        assert sanitize_history_for_provider(history, "bedrock") is history

    def test_messages_without_a_model_count_as_the_providers_own(self):
        history = [{"role": "assistant", "content": "hi", "metadata": {}}]
        assert sanitize_history_for_provider(history, "local") is history

    def test_foreign_history_is_converted_without_touching_the_stored_copy(self):
        history = _history(SONNET, RECOVERED_ID)
        snapshot = repr(history)

        sanitized = sanitize_history_for_provider(history, "local")

        assert repr(history) == snapshot
        assistant, tool = sanitized[2], sanitized[3]
        assert assistant["content"] == "Let me look."
        (call,) = assistant["tool_calls"]
        assert set(call) == {"name", "args", "id", "type"}
        assert call["args"] == {"status": "done"}
        assert call["id"] != RECOVERED_ID and len(call["id"]) <= 40
        assert tool["tool_results"] == [{"tool_call_id": call["id"], "name": "list_jobs", "result": "[1, 2]"}]

    def test_portable_ids_are_kept(self):
        sanitized = sanitize_history_for_provider(_history(SONNET), "local")
        assert sanitized[2]["tool_calls"][0]["id"] == BEDROCK_ID
        assert sanitized[3]["tool_results"][0]["tool_call_id"] == BEDROCK_ID

    def test_a_removed_providers_history_counts_as_foreign(self):
        sanitized = sanitize_history_for_provider(_history("retired:old-model"), "bedrock")
        assert sanitized[2]["content"] == "Let me look."


class TestSwitchingProvidersWithToolCallsInHistory:
    @pytest.mark.parametrize(
        "written_by,replayed_on",
        [(SONNET, f"local:{QWEN}"), (f"local:{QWEN}", SONNET)],
        ids=["bedrock-to-openai-compatible", "openai-compatible-to-bedrock"],
    )
    def test_request_messages_pair_every_tool_call_with_its_result(self, written_by, replayed_on):
        chat_config = ChatConfig().model_copy(update={"model_id": replayed_on})

        messages = _prepare_lc_messages(_history(written_by, RECOVERED_ID), chat_config, replayed_on)

        ai = next(message for message in messages if isinstance(message, AIMessage) and message.tool_calls)
        (tool,) = [message for message in messages if isinstance(message, ToolMessage)]
        assert ai.content == "Let me look."
        assert ai.tool_calls[0]["args"] == {"status": "done"}
        assert ai.tool_calls[0]["id"] == tool.tool_call_id
        assert len(tool.tool_call_id) <= 40


def _lookup_tool() -> StructuredTool:
    def list_jobs(status: str) -> str:
        return "[1, 2]"

    return StructuredTool.from_function(list_jobs, name="list_jobs", description="List jobs by status")


def _tool_manager(tool_call_id: str) -> MagicMock:
    manager = MagicMock()
    manager.execute_tool_calls = AsyncMock(
        return_value=[{"tool_call_id": tool_call_id, "name": "list_jobs", "result": "[1, 2]"}]
    )
    return manager


async def _turn(
    config: ChatConfig, model_id: str, history: list[dict], user_message: str, tool_manager=None
) -> list[dict]:
    """One graph turn on ``model_id`` after ``history`` (the checkpointed conversation); the resulting conversation."""
    config = config.model_copy(update={"model_id": model_id})
    config.langchain_tools = [_lookup_tool()]
    graph = build_chat_graph(config, tool_manager or _tool_manager("unused"))
    run_config = {"configurable": {"thread_id": str(uuid.uuid4())}}
    if history:
        await graph.aupdate_state(run_config, {"messages": history}, as_node="init_turn")
    result = await graph.ainvoke({"user_message": user_message}, config=run_config)
    return result["messages"]


def _tool_call_pairs(openai_messages: list[dict]) -> tuple[list[str], list[str]]:
    calls = [call["id"] for m in openai_messages if m["role"] == "assistant" for call in m.get("tool_calls") or []]
    results = [m["tool_call_id"] for m in openai_messages if m["role"] == "tool"]
    return calls, results


class TestSwitchingThroughTheOpenAICompatibleAdapter:
    """A real chat turn on the OpenAI-compatible adapter (fake server over HTTP) before or after a Bedrock one."""

    @pytest.fixture
    def server(self):
        fake = FakeOpenAIServer().start()
        yield fake
        fake.stop()

    @pytest.fixture
    def config(self, server, monkeypatch, tmp_path) -> ChatConfig:
        monkeypatch.chdir(tmp_path)  # keeps the repo's .env.test out of the way
        gen = install_providers(monkeypatch, BEDROCK, {**LOCAL, "base_url": server.base_url})
        next(gen)
        yield ChatConfig()
        next(gen, None)

    @pytest.mark.asyncio
    async def test_bedrock_history_with_tool_calls_continues_on_the_openai_compatible_provider(self, server, config):
        server.script(Reply(content="Still two jobs."))

        messages = await _turn(config, f"local:{QWEN}", _history(SONNET, RECOVERED_ID)[:-1], "Any new ones?")

        assert messages[-1]["content"] == "Still two jobs."
        assert messages[-1]["metadata"]["model_id"] == f"local:{QWEN}"
        (request,) = server.chat_requests()
        sent = request["body"]["messages"]
        assert [m["role"] for m in sent] == ["system", "user", "assistant", "tool", "assistant", "user"]
        calls, results = _tool_call_pairs(sent)
        assert calls == results and len(calls) == 1 and len(calls[0]) <= 40
        assert all(isinstance(m.get("content"), (str, type(None))) for m in sent)
        assistant = next(m for m in sent if m["role"] == "assistant")
        assert assistant["tool_calls"][0]["function"] == {"name": "list_jobs", "arguments": '{"status": "done"}'}

    @pytest.mark.asyncio
    async def test_openai_compatible_history_with_tool_calls_continues_on_bedrock_and_back(self, server, config):
        server.script(
            Reply(tool_calls=[{"id": "call_0", "name": "list_jobs", "arguments": {"status": "done"}}]),
            Reply(content="Two jobs."),
        )
        first = await _turn(config, f"local:{QWEN}", [], "List the jobs", _tool_manager("call_0"))
        assert first[-1]["content"] == "Two jobs."
        assert [m["role"] for m in server.chat_requests()[0]["body"]["messages"]][-1] == "user"

        # The next turn runs on Bedrock: the Converse request must pair each toolUse with its toolResult.
        follow_up = first + [{"role": "user", "content": "And now?"}]
        bedrock_config = config.model_copy(update={"model_id": SONNET})
        converse, _system = _messages_to_bedrock(_prepare_lc_messages(follow_up, bedrock_config, SONNET))
        tool_uses = [b["toolUse"] for m in converse for b in m["content"] if "toolUse" in b]
        tool_results = [b["toolResult"] for m in converse for b in m["content"] if "toolResult" in b]
        assert [u["toolUseId"] for u in tool_uses] == [r["toolUseId"] for r in tool_results] == ["call_0"]
        assert tool_uses[0]["input"] == {"status": "done"}
        assert not [b for m in converse for b in m["content"] if "text" in b and not b["text"].strip()]

        # Bedrock answers, then the conversation goes back to the OpenAI-compatible provider.
        bedrock_reply = {"role": "assistant", "content": "No change.", "metadata": {"model_id": SONNET}}
        server.script(Reply(content="Back on the gateway."))
        third = await _turn(config, f"local:{QWEN}", follow_up + [bedrock_reply], "Thanks")

        assert third[-1]["content"] == "Back on the gateway."
        calls, results = _tool_call_pairs(server.chat_requests()[-1]["body"]["messages"])
        assert calls == results == ["call_0"]
