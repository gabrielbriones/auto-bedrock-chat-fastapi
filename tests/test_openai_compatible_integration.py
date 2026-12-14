"""XMGPLAT-12421 -- the OpenAI-compatible provider end to end, against a fake server over real HTTP.

The chat graph, the auxiliary callers (titler, summarizer, feedback synthesizer) and the health probe all talk to
:class:`tests.fake_openai_server.FakeOpenAIServer` through the real adapter, ``langchain-openai`` and httpx.
"""

from __future__ import annotations

import json
import logging
import uuid
from unittest.mock import AsyncMock, MagicMock

import pytest
from langchain_core.tools import StructuredTool

from autolangchat.config import ChatConfig
from autolangchat.conversation_titler import generate_conversation_title
from autolangchat.exceptions import LLMClientError, ModelInvocationError, ProviderCallError
from autolangchat.graph.graph import build_chat_graph
from autolangchat.graph.nodes.llm_call import _build_llm
from autolangchat.message_preprocessor import MessagePreprocessor
from autolangchat.providers import ChatModelParams, clear_provider_config_cache, get_provider_registry
from autolangchat.usage.ledger import UsageLedger
from autolangchat.usage.pricing import summarize_usage
from tests.fake_openai_server import Failure, FakeOpenAIServer, Reply, make_tls_files, overflow

KEY = "sk-fake-gateway-key-0123456789"


def _entry(server: FakeOpenAIServer, **extra) -> dict:
    return {
        "id": "local",
        "type": "openai_compatible",
        "label": "Gateway",
        "base_url": server.base_url,
        "credential_ref": "env:GATEWAY_KEY",
        "default": True,
        "default_model": "llama",
        "fallback_model": "llama-big",
        "max_retries": 0,
        "headers": {"X-Team": "platform", "api-key": "env:GATEWAY_KEY"},
        "discovery": True,
        "models": [
            {"id": "llama", "max_input_tokens": 8192, "max_output_tokens": 2048, "supports_top_p": False},
            {"id": "llama-big", "max_input_tokens": 131072},
            {"id": "tiny", "max_input_tokens": 1000},
        ],
        **extra,
    }


@pytest.fixture
def server():
    fake = FakeOpenAIServer().start()
    fake.require_key = KEY
    fake.models = ["llama", "llama-big"]
    yield fake
    fake.stop()


@pytest.fixture
def configure(server, monkeypatch, tmp_path):
    """Make ``entry`` (default: the gateway entry) the provider list and return a fresh ``ChatConfig``."""
    monkeypatch.chdir(tmp_path)  # keeps the repo's .env.test out of the way
    monkeypatch.setenv("GATEWAY_KEY", KEY)
    monkeypatch.delenv("AUTOCHAT_PROVIDERS_FILE", raising=False)

    def apply(**extra) -> ChatConfig:
        monkeypatch.setenv("AUTOCHAT_PROVIDERS", json.dumps([_entry(server, **extra)]))
        clear_provider_config_cache()
        return ChatConfig()

    yield apply
    clear_provider_config_cache()


@pytest.fixture
def config(configure) -> ChatConfig:
    return configure()


def _weather_tool() -> StructuredTool:
    def get_weather(city: str) -> str:
        return "sunny"

    return StructuredTool.from_function(get_weather, name="get_weather", description="Weather of a city")


def _tool_manager() -> MagicMock:
    manager = MagicMock()
    manager.execute_tool_calls = AsyncMock(
        return_value=[{"tool_call_id": "call_0", "name": "get_weather", "result": {"temperature": 21}}]
    )
    return manager


async def _run(config: ChatConfig, text: str, *, stream=False, tool_manager=None, ledger=None, model=None):
    progress: list[dict] = []

    async def on_progress(message):
        progress.append(message)

    configurable = {"thread_id": str(uuid.uuid4()), "usage_ledger": ledger}
    if stream:
        configurable["on_progress"] = on_progress
    if model:
        config = config.model_copy(update={"model_id": model})
    graph = build_chat_graph(config, tool_manager)
    result = await graph.ainvoke(
        {"messages": [{"role": "user", "content": text}], "metadata": {}}, config={"configurable": configurable}
    )
    return result, progress


class TestChat:
    @pytest.mark.asyncio
    async def test_a_streamed_turn_with_tool_calls_completes_and_records_usage(self, server, config):
        config.langchain_tools = [_weather_tool()]
        tools = _tool_manager()
        ledger = UsageLedger("turn-1")
        server.script(
            Reply(
                tool_calls=[{"name": "get_weather", "arguments": {"city": "Paris"}}],
                usage={"prompt_tokens": 20, "completion_tokens": 10},
            ),
            Reply(content="It is sunny in Paris", usage={"prompt_tokens": 30, "completion_tokens": 5}),
        )

        result, progress = await _run(config, "weather in Paris?", stream=True, tool_manager=tools, ledger=ledger)

        final = result["messages"][-1]
        assert final["role"] == "assistant" and final["content"] == "It is sunny in Paris"
        tools.execute_tool_calls.assert_awaited_once()
        (call,) = tools.execute_tool_calls.call_args[0][0]
        assert (call["name"], call["arguments"]) == ("get_weather", {"city": "Paris"})
        assert progress and progress[-1]["message"] == "It is sunny in Paris"

        first, second = server.chat_requests()
        assert first["body"]["stream"] is True and first["body"]["stream_options"] == {"include_usage": True}
        assert first["body"]["tools"][0]["function"]["name"] == "get_weather"
        assert first["headers"]["authorization"] == f"Bearer {KEY}" and first["headers"]["x-team"] == "platform"
        assert first["headers"]["api-key"] == KEY
        assert "top_p" not in first["body"] and first["body"]["max_completion_tokens"] <= 2048
        assert any(m.get("role") == "tool" for m in second["body"]["messages"])

        assert (result["metadata"]["input_tokens"], result["metadata"]["output_tokens"]) == (50, 15)
        assert result["metadata"]["stop_reason"] == "end_turn"
        assert [(e.provider_id, e.input_tokens, e.output_tokens) for e in ledger.events] == [
            ("local", 20, 10),
            ("local", 30, 5),
        ]

    @pytest.mark.asyncio
    async def test_a_turn_without_streaming_uses_the_plain_completion(self, server, config):
        server.script(Reply(content="plain answer", usage={"prompt_tokens": 7, "completion_tokens": 3}))
        result, _ = await _run(config, "hi")

        assert result["messages"][-1]["content"] == "plain answer"
        (request,) = server.chat_requests()
        assert request["body"]["stream"] is False
        assert result["metadata"]["input_tokens"] == 7

    @pytest.mark.asyncio
    async def test_a_backend_that_omits_stream_usage_leaves_usage_unknown(self, server, config):
        server.script(Reply(content="no usage here", usage_on_stream=False))
        ledger = UsageLedger("turn-1")

        result, _ = await _run(config, "hi", stream=True, ledger=ledger)

        assert result["messages"][-1]["content"] == "no usage here"
        assert ledger.events == []
        assert not result["metadata"].get("input_tokens")

    @pytest.mark.asyncio
    async def test_a_length_finish_reason_is_a_max_tokens_stop(self, server, config):
        server.script(Reply(content="cut off mid", finish_reason="length"))
        result, _ = await _run(config, "write a lot")
        assert result["metadata"]["stop_reason"] == "max_tokens"

    @pytest.mark.asyncio
    async def test_undeclared_models_work_with_the_default_profile(self, server, config):
        server.script(Reply(content="served"))
        result, _ = await _run(config, "hi", model="undeclared")
        assert result["messages"][-1]["content"] == "served"
        assert server.chat_requests()[0]["body"]["model"] == "undeclared"


class TestOpenAIProvider:
    """The ``openai`` type with its packaged catalog and prices, served by the fake backend."""

    @pytest.fixture
    def openai_config(self, server, monkeypatch, tmp_path):
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("GATEWAY_KEY", KEY)
        monkeypatch.delenv("AUTOCHAT_PROVIDERS_FILE", raising=False)
        entry = {
            "id": "oai",
            "type": "openai",
            "base_url": server.base_url,
            "credential_ref": "env:GATEWAY_KEY",
            "default": True,
            "default_model": "gpt-4o",
            "fallback_model": "gpt-4o-mini",
            "max_retries": 0,
            "discovery": True,
        }
        monkeypatch.setenv("AUTOCHAT_PROVIDERS", json.dumps([entry]))
        clear_provider_config_cache()
        yield ChatConfig()
        clear_provider_config_cache()

    @pytest.mark.asyncio
    async def test_a_standard_model_turn_keeps_sampling_and_records_cost(self, server, openai_config):
        ledger = UsageLedger("turn-1")
        server.script(Reply(content="hello", usage={"prompt_tokens": 1000, "completion_tokens": 100}))

        result, _ = await _run(openai_config, "hi", ledger=ledger)

        assert result["messages"][-1]["content"] == "hello"
        (request,) = server.chat_requests()
        body = request["body"]
        assert body["model"] == "gpt-4o" and "temperature" in body and "top_p" in body
        assert body["max_completion_tokens"] <= 16384
        summary, estimate = summarize_usage(ledger, final=True)
        # 1000 input tokens at 2.5 and 100 output tokens at 10, per million
        assert estimate.estimated_cost_micros == 3500 and summary["estimated_cost"] == 0.0035

    @pytest.mark.asyncio
    async def test_an_openai_snapshot_answer_is_priced_as_the_requested_model(self, server, openai_config):
        ledger = UsageLedger("turn-1")
        server.script(
            Reply(content="hello", usage={"prompt_tokens": 1000, "completion_tokens": 100}, model="gpt-4o-2024-08-06")
        )

        await _run(openai_config, "hi", ledger=ledger)

        (event,) = ledger.events
        assert event.model_id.endswith("gpt-4o")
        _summary, estimate = summarize_usage(ledger, final=True)
        assert estimate.estimated_cost_micros == 3500

    @pytest.mark.asyncio
    async def test_a_reasoning_model_turn_drops_sampling_and_an_unpriced_model_has_no_cost(self, server, openai_config):
        ledger = UsageLedger("turn-1")
        server.script(Reply(content="thought", usage={"prompt_tokens": 1000, "completion_tokens": 100}))

        await _run(openai_config, "hi", ledger=ledger, model="o3")

        (request,) = server.chat_requests()
        assert request["body"]["model"] == "o3"
        assert "temperature" not in request["body"] and "top_p" not in request["body"]
        assert request["body"]["max_completion_tokens"] <= 100000
        summary, estimate = summarize_usage(ledger, final=True)
        assert estimate is None and summary["estimated_cost"] is None

    @pytest.mark.asyncio
    async def test_a_responses_api_model_turn_records_usage_cost_and_stop_reason(self, server, openai_config):
        # langchain-openai sends gpt-6 models with tools to the Responses API, not to chat completions.
        openai_config.langchain_tools = [_weather_tool()]
        ledger = UsageLedger("turn-1")
        server.script(Reply(content="sunny", usage={"prompt_tokens": 1000, "completion_tokens": 100}))

        result, _ = await _run(openai_config, "hi", ledger=ledger, model="gpt-6-sol", tool_manager=_tool_manager())

        assert result["messages"][-1]["content"] == "sunny"
        assert server.chat_requests() == []
        (request,) = server.responses_requests()
        assert request["body"]["model"] == "gpt-6-sol"
        assert "temperature" not in request["body"] and "top_p" not in request["body"]
        assert result["metadata"]["stop_reason"] == "end_turn"
        assert (result["metadata"]["input_tokens"], result["metadata"]["output_tokens"]) == (1000, 100)
        _summary, estimate = summarize_usage(ledger, final=True)
        assert estimate.estimated_cost_micros == 1000 * 2 + 100 * 10

    @pytest.mark.asyncio
    async def test_a_truncated_responses_api_answer_is_a_max_tokens_stop(self, server, openai_config):
        openai_config.langchain_tools = [_weather_tool()]
        server.script(Reply(content="cut off mid", finish_reason="length"))

        result, _ = await _run(openai_config, "write a lot", model="gpt-6-sol", tool_manager=_tool_manager())

        assert result["messages"][-1]["content"] == "cut off mid"
        assert result["metadata"]["stop_reason"] == "max_tokens"

    @pytest.mark.asyncio
    async def test_a_streamed_responses_api_turn_runs_tools_and_records_usage(self, server, openai_config):
        openai_config.langchain_tools = [_weather_tool()]
        tools = _tool_manager()
        ledger = UsageLedger("turn-1")
        server.script(
            Reply(
                tool_calls=[{"name": "get_weather", "arguments": {"city": "Paris"}}],
                usage={"prompt_tokens": 20, "completion_tokens": 10},
            ),
            Reply(content="It is sunny in Paris", usage={"prompt_tokens": 30, "completion_tokens": 5}),
        )

        result, progress = await _run(
            openai_config, "weather?", stream=True, tool_manager=tools, ledger=ledger, model="gpt-6-sol"
        )

        assert result["messages"][-1]["content"] == "It is sunny in Paris"
        tools.execute_tool_calls.assert_awaited_once()
        assert progress and progress[-1]["message"] == "It is sunny in Paris"
        assert len(server.responses_requests()) == 2 and server.chat_requests() == []
        assert [(e.input_tokens, e.output_tokens) for e in ledger.events] == [(20, 10), (30, 5)]

    @pytest.mark.asyncio
    async def test_discovery_filters_the_packaged_catalog_without_adding_models(self, server, openai_config):
        server.models = ["gpt-4o", "o3", "my-unlisted-model"]
        offered = openai_config.get_available_models()
        assert {"gpt-4o", "gpt-4o-mini", "o3"} <= set(offered)

        discovered = await get_provider_registry(openai_config).get("oai").discover_models()
        openai_config.set_invocable_model_ids(discovered, "oai")

        assert openai_config.get_available_models() == ["gpt-4o", "o3"]


class TestContextOverflow:
    @pytest.mark.asyncio
    async def test_overflow_falls_back_to_the_providers_fallback_model(self, server, config):
        server.always(overflow(), model="llama")
        server.always(Reply(content="answered by the big model"), model="llama-big")
        ledger = UsageLedger("turn-1")

        result, _ = await _run(config, "a long question", ledger=ledger)

        assert [r["body"]["model"] for r in server.chat_requests()] == ["llama", "llama", "llama-big"]
        assert result["messages"][-1]["content"] == "answered by the big model"
        assert result["metadata"]["fallback_model_used"] is True
        assert result["metadata"]["fallback_model"] == "llama-big"
        assert result["metadata"]["emergency_retruncation_applied"] is True
        assert [(e.provider_id, e.purpose) for e in ledger.events] == [("local", "retry")]

    @pytest.mark.asyncio
    async def test_an_emergency_retruncation_can_avoid_the_fallback(self, server, config):
        server.script(overflow(), Reply(content="fits now"), model="llama")
        result, _ = await _run(config, "a long question")

        assert [r["body"]["model"] for r in server.chat_requests()] == ["llama", "llama"]
        assert result["metadata"]["fallback_model_used"] is False

    @pytest.mark.asyncio
    async def test_a_failed_retry_logs_the_underlying_error(self, server, config, caplog):
        from autolangchat.exceptions import ContextWindowExceededError

        server.script(overflow(), Failure(400, f"Unsupported parameter for {KEY}"), model="llama")
        with caplog.at_level(logging.ERROR), pytest.raises(ContextWindowExceededError):
            await _run(config, "a long question")

        assert "Unsupported parameter" in caplog.text and KEY not in caplog.text

    @pytest.mark.asyncio
    async def test_overflow_in_both_models_is_reported(self, server, config):
        from autolangchat.exceptions import ContextWindowExceededError

        server.always(overflow())
        with pytest.raises(ContextWindowExceededError):
            await _run(config, "a long question")


class TestDeclaredLimits:
    @pytest.mark.asyncio
    async def test_a_model_with_only_declared_limits_is_truncated_to_them(self, server, configure):
        config = configure(default_model="tiny", fallback_model=None)
        server.script(Reply(content="ok"))
        huge = "word " * 100_000  # 500k chars against a declared 1000-token window

        result, _ = await _run(config, huge)

        (request,) = server.chat_requests()
        sent = sum(len(str(m.get("content"))) for m in request["body"]["messages"])
        assert request["body"]["model"] == "tiny" and sent < len(huge) / 10
        assert result["messages"][-1]["content"] == "ok"


class TestAuxiliaryCalls:
    @pytest.mark.asyncio
    async def test_the_titler_works_through_the_adapter(self, server, config):
        server.script(Reply(content='"Weather in Paris"'))
        client = get_provider_registry(config).build_chat_model("llama", ChatModelParams(max_tokens=60))
        messages = [{"role": "user", "content": "what is the weather in Paris?"}]

        title = await generate_conversation_title(client, messages)

        assert title == "Weather in Paris"
        (request,) = server.chat_requests()
        assert request["body"]["max_completion_tokens"] == 60

    @pytest.mark.asyncio
    async def test_the_summarizer_works_through_the_adapter_and_is_recorded(self, server, config):
        server.script(Reply(content="a short summary", usage={"prompt_tokens": 40, "completion_tokens": 6}))
        ledger = UsageLedger("turn-1")
        processor = MessagePreprocessor(
            config=config,
            llm_client=_build_llm("llama-big", config),
            usage_ledger=ledger,
            llm_model_id="llama-big",
        )

        assert await processor._summarize_with_llm("x" * 400, 40) == "a short summary"

        (event,) = ledger.events
        assert (event.purpose, event.provider_id, event.model_id, event.input_tokens) == (
            "summarization",
            "local",
            "llama-big",
            40,
        )
        assert server.chat_requests()[0]["body"]["model"] == "llama-big"

    @pytest.mark.asyncio
    async def test_the_feedback_synthesizer_works_through_the_adapter(self, server, config):
        from autolangchat.admin.synthesizer import FeedbackSynthesizer, _usage_scope

        server.script(Reply(content="  synthesized article  ", usage={"prompt_tokens": 25, "completion_tokens": 4}))
        synthesizer = FeedbackSynthesizer(model_id="llama-big", chat_config=config)

        async with _usage_scope("test"):
            text = await synthesizer._invoke_llm(
                [{"role": "system", "content": "be brief"}, {"role": "user", "content": "summarize this"}]
            )

        assert text == "  synthesized article  "
        (request,) = server.chat_requests()
        assert request["body"]["model"] == "llama-big" and request["body"]["temperature"] == 0.0


class TestAuxiliaryFailuresDoNotLeakSecrets:
    """The gateway below echoes the key it was sent (as some do); no caller may log or return it."""

    @pytest.fixture
    def rejecting(self, server):
        server.require_key = "another-key"
        return server

    @pytest.mark.asyncio
    async def test_the_titler_neither_logs_nor_returns_the_key(self, rejecting, config, caplog):
        client = get_provider_registry(config).build_chat_model("llama", ChatModelParams(max_tokens=60))
        with caplog.at_level(logging.DEBUG):
            title = await generate_conversation_title(client, [{"role": "user", "content": "hello there"}])

        assert title == "hello there"  # the fallback
        assert "title generation failed" in caplog.text
        assert KEY not in caplog.text

    @pytest.mark.asyncio
    async def test_the_summarizer_failure_carries_no_key_and_no_chain(self, rejecting, config):
        processor = MessagePreprocessor(config=config, llm_client=_build_llm("llama", config))

        with pytest.raises(ProviderCallError) as excinfo:
            await processor._summarize_with_llm("x" * 400, 40)

        assert KEY not in str(excinfo.value)
        assert excinfo.value.__cause__ is None and excinfo.value.__suppress_context__ is True
        assert excinfo.value.status_code == 401

    @pytest.mark.asyncio
    async def test_the_synthesizer_failure_carries_no_key(self, rejecting, config):
        from autolangchat.admin.synthesizer import FeedbackSynthesizer, _usage_scope

        synthesizer = FeedbackSynthesizer(model_id="llama-big", chat_config=config)
        async with _usage_scope("test"):
            with pytest.raises(ProviderCallError) as excinfo:
                await synthesizer._invoke_llm([{"role": "user", "content": "summarize this"}])

        assert KEY not in str(excinfo.value)

    @pytest.mark.asyncio
    async def test_a_streaming_failure_carries_no_key_and_no_chain(self, rejecting, config):
        client = get_provider_registry(config).build_chat_model("llama", ChatModelParams())

        with pytest.raises(ProviderCallError) as excinfo:
            async for _chunk in client.astream("hi"):
                pass

        assert KEY not in str(excinfo.value) and excinfo.value.__cause__ is None

    @pytest.mark.asyncio
    async def test_the_error_code_survives_for_overflow_detection(self, server, config):
        server.script(overflow())
        client = get_provider_registry(config).build_chat_model("llama", ChatModelParams())

        with pytest.raises(ProviderCallError) as excinfo:
            await client.ainvoke("hi")

        assert excinfo.value.code == "context_length_exceeded"
        assert get_provider_registry(config).get("local").is_context_overflow(excinfo.value)


class TestErrorsAndDiscovery:
    @pytest.mark.asyncio
    async def test_health_succeeds_against_a_working_backend(self, server, config):
        server.script(Reply(content="hello"))
        await get_provider_registry(config).health("llama")

    @pytest.mark.asyncio
    async def test_a_rejected_key_is_reported_without_the_key(self, server, config, monkeypatch):
        server.require_key = "another-key"
        with pytest.raises(LLMClientError) as excinfo:
            await get_provider_registry(config).health("llama")
        assert KEY not in str(excinfo.value) and "Provider 'local' did not serve model 'llama'" in str(excinfo.value)

    @pytest.mark.asyncio
    async def test_a_chat_turn_with_a_rejected_key_does_not_leak_it(self, server, config, caplog):
        server.require_key = "another-key"
        with caplog.at_level(logging.DEBUG), pytest.raises(ModelInvocationError) as excinfo:
            await _run(config, "hi")
        assert KEY not in str(excinfo.value) and KEY not in excinfo.value.reason
        assert KEY not in caplog.text

    @pytest.mark.asyncio
    async def test_an_unreachable_backend_is_a_clear_error(self, server, config):
        server.stop()
        with pytest.raises(LLMClientError) as excinfo:
            await get_provider_registry(config).health("llama")
        assert "did not serve model 'llama'" in str(excinfo.value) and KEY not in str(excinfo.value)

    @pytest.mark.asyncio
    async def test_discovery_reads_the_served_model_ids(self, server, config):
        provider = get_provider_registry(config).get("local")
        assert await provider.discover_models() == {"llama", "llama-big"}
        (request,) = [r for r in server.requests if r["path"] == "/v1/models"]
        assert request["headers"]["authorization"] == f"Bearer {KEY}" and request["headers"]["x-team"] == "platform"

    @pytest.mark.asyncio
    async def test_a_failing_models_endpoint_degrades_to_the_declared_list(self, server, config):
        server.models_failure = Failure(500, "down")
        assert await get_provider_registry(config).get("local").discover_models() is None
        assert config.get_available_models() == ["llama", "llama-big", "tiny"]

    @pytest.mark.asyncio
    async def test_the_openai_type_talks_to_the_same_backend(self, server, configure, monkeypatch):
        entry = _entry(server, type="openai")
        del entry["headers"]  # the openai type has no extra-headers option
        monkeypatch.setenv("AUTOCHAT_PROVIDERS", json.dumps([entry]))
        clear_provider_config_cache()
        config = ChatConfig()
        server.script(Reply(content="from the openai type"))
        result, _ = await _run(config, "hi")
        assert result["messages"][-1]["content"] == "from the openai type"


class TestTlsTrust:
    """TLS trust is the deployment's: ``REQUESTS_CA_BUNDLE``, which httpx ignores by itself, is honored."""

    @pytest.fixture
    def tls(self, tmp_path, monkeypatch):
        pytest.importorskip("cryptography")  # an optional dependency (the sso / mcp extras)
        ca, cert, key = make_tls_files(tmp_path)
        fake = FakeOpenAIServer().start(certfile=cert, keyfile=key)
        fake.require_key = KEY
        fake.models = ["llama", "llama-big"]
        for name in ("REQUESTS_CA_BUNDLE", "SSL_CERT_FILE", "SSL_CERT_DIR", "HTTPS_PROXY", "https_proxy", "ALL_PROXY"):
            monkeypatch.delenv(name, raising=False)
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("GATEWAY_KEY", KEY)
        monkeypatch.setenv("AUTOCHAT_PROVIDERS", json.dumps([_entry(fake)]))
        clear_provider_config_cache()
        yield fake, ca
        clear_provider_config_cache()
        fake.stop()

    @pytest.mark.asyncio
    async def test_a_private_ca_is_trusted_through_requests_ca_bundle(self, tls, monkeypatch):
        fake, ca = tls
        fake.script(Reply(content="over tls"))
        monkeypatch.setenv("REQUESTS_CA_BUNDLE", ca)

        result, _ = await _run(ChatConfig(), "hi")

        assert fake.base_url.startswith("https://")
        assert result["messages"][-1]["content"] == "over tls"

    @pytest.mark.asyncio
    async def test_without_the_bundle_the_failure_names_the_fix(self, tls):
        with pytest.raises(LLMClientError) as excinfo:
            await get_provider_registry(ChatConfig()).health("llama")
        message = str(excinfo.value)
        assert "CERTIFICATE_VERIFY_FAILED" in message and "REQUESTS_CA_BUNDLE" in message and KEY not in message

    @pytest.mark.asyncio
    async def test_discovery_uses_the_same_trust(self, tls, monkeypatch):
        fake, ca = tls
        monkeypatch.setenv("REQUESTS_CA_BUNDLE", ca)
        provider = get_provider_registry(ChatConfig()).get("local")
        assert await provider.discover_models() == {"llama", "llama-big"}
