"""XMGPLAT-11193 Part 2 — Bedrock error handling in ``llm_call``.

Covers the two failure paths added for the "only Claude Sonnet 5 works" bug:

* raw Bedrock failures are wrapped in :class:`ModelInvocationError` so the
  chat UI shows the real reason instead of the generic "trouble with the AI
  model" bucket (acceptance criterion 8);
* a model that Bedrock says can only be invoked through a cross-region
  inference profile is retried once with a region-prefixed id derived from
  the provider entry's ``region``.
"""

from __future__ import annotations

import ast
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from autolangchat.artifacts import ArtifactStore
from autolangchat.config import ChatConfig
from autolangchat.context_budget import ContextBudget, estimate_message_tokens
from autolangchat.exceptions import ContextWindowExceededError, ModelInvocationError
from autolangchat.graph.nodes.llm_call import (
    _build_llm,
    _chunk_text,
    _from_langchain_message,
    _wrap_model_invocation_error,
    llm_call_node,
)
from autolangchat.graph.nodes.preprocess import (
    _estimate_pending_message_budgets,
    prepare_message_artifacts,
    preprocess_node,
)
from autolangchat.providers import (
    BaseModelProvider,
    ModelCapabilities,
    ModelRef,
    ProviderConfig,
    ProviderRegistry,
    get_provider_registry,
)
from autolangchat.providers.bedrock import infer_profile_prefix_for_region as _infer_profile_prefix_for_region
from autolangchat.providers.bedrock import requires_inference_profile as _requires_inference_profile
from autolangchat.providers.bedrock import (
    retry_model_id_with_inference_profile as _retry_model_id_with_inference_profile,
)
from autolangchat.usage.ledger import UsageLedger

LLAMA_3_3 = "meta.llama3-3-70b-instruct-v1:0"
INFERENCE_PROFILE_ERROR = (
    "An error occurred (ValidationException): Invocation of model ID "
    f"{LLAMA_3_3} with on-demand throughput isn't supported. Retry your "
    "request with the ID or ARN of an inference profile that contains this model."
)
# The real boto3/Bedrock exception text uses a typographic right single
# quotation mark (U+2019) in "isn\u2019t", not a plain ASCII apostrophe --
# regression fixture for the bug where the detection phrase silently never
# matched real errors (only the ASCII-apostrophe test fixture above).
INFERENCE_PROFILE_ERROR_CURLY_QUOTE = (
    "An error occurred (ValidationException) when calling the Converse operation: "
    f"Invocation of model ID {LLAMA_3_3} with on-demand throughput isn\u2019t supported. "
    "Retry your request with the ID or ARN of an inference profile that contains this model."
)


def _config(**overrides) -> ChatConfig:
    return ChatConfig().model_copy(update=overrides)


def _state():
    return {"messages": [{"role": "user", "content": "hi"}], "metadata": {}}


def _runnable_config(chat_config):
    return {"configurable": {"chat_config": chat_config}}


def _ai_message(content: str = "hello", stop_reason: str | None = None):
    msg = MagicMock()
    msg.content = content
    msg.tool_calls = []
    msg.usage_metadata = None
    msg.response_metadata = {"stopReason": stop_reason} if stop_reason else {}
    return msg


class TestMessageContextBudgets:
    @pytest.mark.asyncio
    async def test_primary_invocation_reuses_preprocessing_without_repeating_checks(self):
        config = _runnable_config(_config())
        state = await preprocess_node(_state(), config)
        llm = MagicMock()
        llm.ainvoke = AsyncMock(return_value=_ai_message())
        with (
            patch("autolangchat.graph.nodes.llm_call._build_llm", return_value=llm),
            patch("autolangchat.graph.nodes.llm_call.prepare_message_artifacts") as prepare,
        ):
            result = await llm_call_node(state, config)
        prepare.assert_not_called()
        assert result["metadata"]["message_context_budget"] == state["metadata"]["message_context_budget"]

    @pytest.mark.parametrize(
        "roles,expected_indices",
        [
            (["system", "user", "user"], [1, 2]),
            (["user", "user"], [0, 1]),
            (["system", "user", "assistant", "user", "user"], [3, 4]),
            (["system", "user", "assistant", "tool", "tool"], [3, 4]),
            (["system", "user", "assistant"], []),
            ([], []),
        ],
    )
    def test_only_messages_since_last_assistant_or_system_are_estimated(self, roles, expected_indices):
        messages = [{"role": role, "content": f"message {index}"} for index, role in enumerate(roles)]
        chat_config = _config()
        budget = ContextBudget.for_turn(chat_config)

        result = _estimate_pending_message_budgets(messages, chat_config)

        assert [entry["message_index"] for entry in result["messages"]] == expected_indices
        assert [entry["estimated_tokens"] for entry in result["messages"]] == [
            estimate_message_tokens(messages[index], family=budget.model_family) for index in expected_indices
        ]

    @pytest.mark.parametrize("offset,exceeds", [(-1, False), (0, False), (1, True)])
    def test_threshold_is_strictly_greater_than_configured_fraction(self, offset, exceeds):
        message = {"role": "user", "content": "message"}
        chat_config = _config()
        budget = ContextBudget.for_turn(chat_config)
        estimated_tokens = estimate_message_tokens(message, family=budget.model_family)
        threshold = estimated_tokens - offset
        chat_config = chat_config.model_copy(
            update={"context_budget_safety_fraction": threshold / budget.max_input_tokens}
        )

        result = _estimate_pending_message_budgets([message], chat_config)

        assert result["messages"][0]["exceeds_threshold"] is exceeds
        assert message == {"role": "user", "content": "message"}

    def test_smaller_effective_model_changes_threshold(self):
        message = {"role": "user", "content": "word " * 10_000}
        large = _estimate_pending_message_budgets([message], _config(model_id="us.anthropic.claude-sonnet-5"))
        small = _estimate_pending_message_budgets([message], _config(model_id="qwen.qwen3-32b-v1:0"))

        assert large["messages"][0]["exceeds_threshold"] is False
        assert small["messages"][0]["exceeds_threshold"] is True

    @pytest.mark.asyncio
    @pytest.mark.parametrize("streaming", [False, True])
    async def test_estimates_before_every_tool_loop_invocation(self, streaming):
        from langchain_core.messages import AIMessageChunk

        chat_config = _config()
        state = {"messages": [{"role": "system", "content": "system"}, {"role": "user", "content": "hi"}]}
        llm = MagicMock()
        invocation_estimates = []

        async def invoke(_messages):
            invocation_estimates.append(estimator.call_count)
            return _ai_message()

        async def stream(_messages):
            invocation_estimates.append(estimator.call_count)
            yield AIMessageChunk(content="hello")

        llm.ainvoke = AsyncMock(side_effect=invoke)
        llm.astream = stream
        runnable_config = _runnable_config(chat_config)
        if streaming:
            runnable_config["configurable"]["on_progress"] = AsyncMock()

        with (
            patch("autolangchat.graph.nodes.llm_call._build_llm", return_value=llm),
            patch(
                "autolangchat.graph.nodes.preprocess._estimate_pending_message_budgets",
                wraps=_estimate_pending_message_budgets,
            ) as estimator,
        ):
            state.update(await preprocess_node(state, runnable_config))
            first = await llm_call_node(state, runnable_config)
            state = {
                "messages": state["messages"]
                + [
                    {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "name": "lookup", "args": {}}]},
                    {
                        "role": "tool",
                        "content": "",
                        "tool_results": [{"tool_call_id": "c1", "name": "lookup", "result": {"answer": "found"}}],
                    },
                ],
                "metadata": first["metadata"],
            }
            state.update(await preprocess_node(state, runnable_config))
            second = await llm_call_node(state, runnable_config)

        assert invocation_estimates == [1, 2]
        assert [entry["message_index"] for entry in first["metadata"]["message_context_budget"]["messages"]] == [1]
        assert [entry["message_index"] for entry in second["metadata"]["message_context_budget"]["messages"]] == [3]
        assert second["metadata"]["message_context_budget"]["messages"][0]["estimated_tokens"] > 0


class TestInferenceProfileDetection:
    def test_detects_bedrock_on_demand_throughput_error(self):
        assert _requires_inference_profile(Exception(INFERENCE_PROFILE_ERROR)) is True

    def test_ignores_unrelated_errors(self):
        assert _requires_inference_profile(Exception("AccessDeniedException")) is False

    def test_detects_real_bedrock_curly_apostrophe_error(self):
        # Regression test: the real Bedrock message uses "isn\u2019t" (curly
        # apostrophe), not "isn't" (ASCII apostrophe).
        assert _requires_inference_profile(Exception(INFERENCE_PROFILE_ERROR_CURLY_QUOTE)) is True

    @pytest.mark.parametrize(
        "region,expected",
        [
            ("us-west-2", "us"),
            ("eu-central-1", "eu"),
            ("ap-northeast-1", "jp"),
            ("ap-southeast-2", "au"),
            ("sa-east-1", "us"),  # unknown region falls back to the broadest profile
            (None, "us"),
        ],
    )
    def test_profile_prefix_for_region(self, region, expected):
        assert _infer_profile_prefix_for_region(region) == expected

    def test_bare_model_id_gets_a_region_prefix(self):
        retry_id = _retry_model_id_with_inference_profile(LLAMA_3_3, "global", "eu-west-1")
        assert retry_id == f"eu.{LLAMA_3_3}"

    def test_already_prefixed_model_id_has_nothing_to_retry_with(self):
        assert _retry_model_id_with_inference_profile(f"us.{LLAMA_3_3}", "global", "us-east-1") is None


class TestWrapModelInvocationError:
    def test_carries_model_id_and_raw_reason(self):
        config = _config()
        err = _wrap_model_invocation_error(LLAMA_3_3, Exception("boom"), config)

        assert isinstance(err, ModelInvocationError)
        assert err.model_id == LLAMA_3_3
        assert err.reason == "boom"
        assert LLAMA_3_3 in str(err)
        assert config.get_model_display_name(LLAMA_3_3) in str(err)

    def test_adds_a_hint_for_the_inference_profile_case(self):
        err = _wrap_model_invocation_error(LLAMA_3_3, Exception(INFERENCE_PROFILE_ERROR), _config())
        assert "inference profile" in str(err).lower()

    def test_no_hint_for_unrelated_errors(self):
        err = _wrap_model_invocation_error(LLAMA_3_3, Exception("AccessDeniedException"), _config())
        assert "cross-region inference" not in str(err)


class TestLLMCallNodeErrorPaths:
    @pytest.mark.asyncio
    async def test_bedrock_failure_is_wrapped(self):
        chat_config = _config(model_id=LLAMA_3_3, fallback_model=None)
        llm = MagicMock()
        llm.ainvoke = AsyncMock(side_effect=Exception("AccessDeniedException"))

        with patch("autolangchat.graph.nodes.llm_call._build_llm", return_value=llm):
            with pytest.raises(ModelInvocationError) as exc_info:
                await llm_call_node(_state(), _runnable_config(chat_config))

        assert exc_info.value.model_id == LLAMA_3_3
        assert "AccessDeniedException" in exc_info.value.reason

    @pytest.mark.asyncio
    async def test_retries_once_with_an_inference_profile_id(self):
        chat_config = _config(model_id=LLAMA_3_3, fallback_model=None)
        failing_llm = MagicMock()
        failing_llm.ainvoke = AsyncMock(side_effect=Exception(INFERENCE_PROFILE_ERROR))
        working_llm = MagicMock()
        working_llm.ainvoke = AsyncMock(return_value=_ai_message())

        with patch(
            "autolangchat.graph.nodes.llm_call._build_llm",
            side_effect=[failing_llm, working_llm],
        ) as mock_build:
            result = await llm_call_node(_state(), _runnable_config(chat_config))

        assert mock_build.call_args_list[1].args[0] == f"us.{LLAMA_3_3}"
        assert result["metadata"]["inference_profile_model_id"] == f"us.{LLAMA_3_3}"
        assert result["metadata"]["message_context_budget"]["model_id"] == f"us.{LLAMA_3_3}"
        assert result["messages"][-1]["content"] == "hello"

    @pytest.mark.asyncio
    async def test_failed_inference_profile_retry_is_wrapped(self):
        chat_config = _config(model_id=LLAMA_3_3, fallback_model=None)
        failing_llm = MagicMock()
        failing_llm.ainvoke = AsyncMock(side_effect=Exception(INFERENCE_PROFILE_ERROR))

        with patch("autolangchat.graph.nodes.llm_call._build_llm", return_value=failing_llm):
            with pytest.raises(ModelInvocationError) as exc_info:
                await llm_call_node(_state(), _runnable_config(chat_config))

        # The user-facing error names the model they actually selected, not
        # the internal retry id.
        assert exc_info.value.model_id == LLAMA_3_3

    @pytest.mark.asyncio
    async def test_context_window_error_still_uses_the_fallback_model(self):
        chat_config = _config(model_id=LLAMA_3_3, fallback_model="us.anthropic.claude-sonnet-5")
        failing_llm = MagicMock()
        failing_llm.ainvoke = AsyncMock(side_effect=Exception("Input is too long for requested model"))
        working_llm = MagicMock()
        working_llm.ainvoke = AsyncMock(return_value=_ai_message())

        # A context-window error goes through emergency re-truncation on the
        # primary model first; only when that retry also overflows does the
        # fallback model get used. Hence three clients: primary, re-truncated
        # primary, fallback.
        with (
            patch(
                "autolangchat.graph.nodes.llm_call._build_llm",
                side_effect=[failing_llm, failing_llm, working_llm],
            ),
            patch(
                "autolangchat.graph.nodes.preprocess._estimate_pending_message_budgets",
                wraps=_estimate_pending_message_budgets,
            ) as estimator,
        ):
            result = await llm_call_node(_state(), _runnable_config(chat_config))

        assert [call.args[1].model_id for call in estimator.call_args_list] == [
            chat_config.model_id,
            chat_config.model_id,
            chat_config.fallback_model,
        ]
        assert result["metadata"]["emergency_retruncation_applied"] is True
        assert result["metadata"]["fallback_model_used"] is True
        assert result["metadata"]["fallback_model"] == chat_config.fallback_model
        assert result["metadata"]["message_context_budget"]["model_id"] == chat_config.fallback_model

    @pytest.mark.asyncio
    async def test_fallback_retry_is_recorded_as_a_retry_on_the_fallback_model(self):
        chat_config = _config(model_id=LLAMA_3_3, fallback_model="us.anthropic.claude-sonnet-5")
        failing_llm = MagicMock()
        failing_llm.ainvoke = AsyncMock(side_effect=Exception("Input is too long for requested model"))
        reply = _ai_message()
        reply.usage_metadata = {"input_tokens": 70, "output_tokens": 9}
        working_llm = MagicMock()
        working_llm.ainvoke = AsyncMock(return_value=reply)
        ledger = UsageLedger("turn-1")
        config = {"configurable": {"chat_config": chat_config, "usage_ledger": ledger}}

        with patch(
            "autolangchat.graph.nodes.llm_call._build_llm",
            side_effect=[failing_llm, failing_llm, working_llm],
        ):
            await llm_call_node(_state(), config)

        (event,) = ledger.events
        assert (event.purpose, event.model_id, event.model_family) == ("retry", chat_config.fallback_model, "anthropic")
        assert (event.input_tokens, event.output_tokens) == (70, 9)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("role", ["user", "tool"])
    async def test_fallback_receives_the_marker_created_for_its_smaller_context(self, role):
        chat_config = _config(
            model_id="us.anthropic.claude-sonnet-5",
            fallback_model="qwen.qwen3-32b-v1:0",
            enable_ai_summarization=False,
            langchain_tools=[SimpleNamespace(name="read_content_range"), SimpleNamespace(name="grep_content")],
        )
        text = "counter,value\n" * 8000
        message = {"role": role, "content": text}
        if role == "tool":
            message["tool_results"] = [{"name": "download", "tool_call_id": "t1", "result": text}]
        store = ArtifactStore()
        store.register_connection("conn", "user")
        scope = store.activate("conn", "thread", "user")
        config = {"configurable": {"chat_config": chat_config, "artifact_store": store, "artifact_scope": scope}}
        try:
            messages, estimates = prepare_message_artifacts([message], chat_config, config)
            assert estimates["messages"][0]["exceeds_threshold"] is False
            invoke = AsyncMock(
                side_effect=[
                    Exception("Input is too long for requested model"),
                    Exception("Input is too long for requested model"),
                    _ai_message(),
                ]
            )
            with (
                patch("autolangchat.graph.nodes.llm_call._build_llm"),
                patch("autolangchat.graph.nodes.llm_call._invoke_with_streaming", invoke),
            ):
                result = await llm_call_node({"messages": messages}, config)

            primary_content = invoke.call_args_list[0].args[1][-1].content
            fallback_content = invoke.call_args_list[2].args[1][-1].content
            assert primary_content == text
            assert len(fallback_content) < 3000
            marker = ast.literal_eval(fallback_content)
            assert marker["read_hint"].startswith("Call read_content_range")
            assert store.get_meta(scope, marker["artifact_handle"])["size_bytes"] == len(text.encode())
            replaced = result["messages"][0]
            expected = replaced["content"] if role == "user" else str(replaced["tool_results"][0]["result"])
            assert fallback_content == expected
            assert result["metadata"]["fallback_model_used"] is True
        finally:
            store.close()

    @pytest.mark.asyncio
    async def test_both_models_failing_raises_context_window_error(self):
        chat_config = _config(model_id=LLAMA_3_3, fallback_model="us.anthropic.claude-sonnet-5")
        failing_llm = MagicMock()
        failing_llm.ainvoke = AsyncMock(side_effect=Exception("Input is too long for requested model"))

        with patch("autolangchat.graph.nodes.llm_call._build_llm", return_value=failing_llm):
            with pytest.raises(ContextWindowExceededError):
                await llm_call_node(_state(), _runnable_config(chat_config))


class _HookProvider(BaseModelProvider):
    """Non-Bedrock provider whose hooks drive the node's retry, overflow and usage handling."""

    type = "fake"

    def __init__(self, llms):
        super().__init__(ProviderConfig("local", "fake"))
        self.llms = list(llms)
        self.refs = []

    def build_chat_model(self, ref, params, tools=None):
        self.refs.append(ref)
        return self.llms.pop(0)

    def build_embeddings(self, ref):
        raise NotImplementedError

    def list_models(self):
        return []

    def capabilities(self, ref):
        return ModelCapabilities()

    async def health(self, ref):
        return None

    def is_context_overflow(self, exc):
        return "window full" in str(exc)

    def retry_ref_for_error(self, ref, exc):
        return ModelRef("local", f"{ref.model_id}-retry") if "retry elsewhere" in str(exc) else None

    def normalize_usage(self, usage_metadata):
        return {"input_tokens": 1, "output_tokens": 2}


def _llm(side_effect):
    llm = MagicMock()
    llm.ainvoke = AsyncMock(side_effect=side_effect)
    return llm


class TestProviderHooks:
    """XMGPLAT-11854: the node relies only on ModelProvider hooks, so new adapters need no graph changes."""

    @pytest.mark.asyncio
    async def test_retry_ref_and_usage_come_from_the_provider(self):
        provider = _HookProvider([_llm([Exception("retry elsewhere")]), _llm([_ai_message()])])
        ledger = UsageLedger("turn-provider-hooks")
        config = {"configurable": {"chat_config": _config(model_id="m1", fallback_model=None), "usage_ledger": ledger}}

        with patch(
            "autolangchat.graph.nodes.llm_call.get_provider_registry", return_value=ProviderRegistry([provider])
        ):
            result = await llm_call_node(_state(), config)

        assert provider.refs == [ModelRef("local", "m1"), ModelRef("local", "m1-retry")]
        assert result["metadata"]["inference_profile_model_id"] == "m1-retry"
        assert result["messages"][-1]["metadata"]["usage"] == {"input_tokens": 1, "output_tokens": 2}
        assert len(ledger.events) == 1
        assert (ledger.events[0].purpose, ledger.events[0].model_id) == ("retry", "m1-retry")
        assert (ledger.events[0].input_tokens, ledger.events[0].output_tokens) == (1, 2)

    @pytest.mark.asyncio
    async def test_context_overflow_is_classified_by_the_provider(self):
        provider = _HookProvider([_llm([Exception("window full")]), _llm([_ai_message()])])
        # Truncation thresholds still come from the Bedrock profile table (XMGPLAT-12420), so use a profiled id.
        chat_config = _config(model_id=LLAMA_3_3, fallback_model=None)

        with patch(
            "autolangchat.graph.nodes.llm_call.get_provider_registry", return_value=ProviderRegistry([provider])
        ):
            result = await llm_call_node(_state(), _runnable_config(chat_config))

        assert result["metadata"]["emergency_retruncation_applied"] is True
        assert provider.refs == [ModelRef("local", LLAMA_3_3), ModelRef("local", LLAMA_3_3)]

    def test_build_llm_accepts_a_provider_prefixed_id(self):
        provider = _HookProvider([MagicMock()])
        registry = ProviderRegistry([get_provider_registry().default, provider], "bedrock")

        with patch("autolangchat.graph.nodes.llm_call.get_provider_registry", return_value=registry):
            _build_llm("local:m1", _config())

        assert provider.refs == [ModelRef("local", "m1")]


class TestStopReasonMetadata:
    """XMGPLAT-11208: Bedrock Converse's response_metadata["stopReason"] must
    be surfaced into graph_result["metadata"]["stop_reason"] so callers (e.g.
    Workload Analyzer's Stage 2 report generator) can distinguish a genuine
    empty response from a truncated one."""

    @pytest.mark.asyncio
    async def test_stop_reason_is_surfaced_into_top_level_metadata(self):
        chat_config = _config(model_id="us.anthropic.claude-sonnet-5")
        llm = MagicMock()
        llm.ainvoke = AsyncMock(return_value=_ai_message(stop_reason="max_tokens"))

        with patch("autolangchat.graph.nodes.llm_call._build_llm", return_value=llm):
            result = await llm_call_node(_state(), _runnable_config(chat_config))

        assert result["metadata"]["stop_reason"] == "max_tokens"
        assert result["messages"][-1]["metadata"]["stop_reason"] == "max_tokens"

    @pytest.mark.asyncio
    async def test_missing_stop_reason_surfaces_as_none(self):
        chat_config = _config(model_id="us.anthropic.claude-sonnet-5")
        llm = MagicMock()
        llm.ainvoke = AsyncMock(return_value=_ai_message())

        with patch("autolangchat.graph.nodes.llm_call._build_llm", return_value=llm):
            result = await llm_call_node(_state(), _runnable_config(chat_config))

        assert result["metadata"]["stop_reason"] is None

    @pytest.mark.asyncio
    async def test_anomalous_stop_reason_logs_a_warning(self, caplog):
        chat_config = _config(model_id="us.anthropic.claude-sonnet-5")
        llm = MagicMock()
        llm.ainvoke = AsyncMock(return_value=_ai_message(stop_reason="max_tokens"))

        with patch("autolangchat.graph.nodes.llm_call._build_llm", return_value=llm):
            with caplog.at_level(logging.WARNING, logger="autolangchat.graph.nodes.llm_call"):
                await llm_call_node(_state(), _runnable_config(chat_config))

        assert any("max_tokens" in record.message for record in caplog.records)
        assert all(record.levelno == logging.WARNING for record in caplog.records)

    @pytest.mark.asyncio
    async def test_expected_stop_reasons_do_not_log_a_warning(self, caplog):
        chat_config = _config(model_id="us.anthropic.claude-sonnet-5")
        llm = MagicMock()
        llm.ainvoke = AsyncMock(return_value=_ai_message(stop_reason="end_turn"))

        with patch("autolangchat.graph.nodes.llm_call._build_llm", return_value=llm):
            with caplog.at_level(logging.WARNING, logger="autolangchat.graph.nodes.llm_call"):
                await llm_call_node(_state(), _runnable_config(chat_config))

        assert caplog.records == []


class TestTokenUsageLogging:
    @pytest.mark.asyncio
    async def test_logs_current_response_and_cumulative_token_usage(self, caplog):
        chat_config = _config(model_id="us.anthropic.claude-sonnet-5")
        llm = MagicMock()
        ai_message = _ai_message()
        ai_message.usage_metadata = {"input_tokens": 12, "output_tokens": 34}
        llm.ainvoke = AsyncMock(return_value=ai_message)
        state = _state()
        state["metadata"] = {"input_tokens": 5, "output_tokens": 6}

        with patch("autolangchat.graph.nodes.llm_call._build_llm", return_value=llm):
            with caplog.at_level(logging.DEBUG, logger="autolangchat.graph.nodes.llm_call"):
                result = await llm_call_node(state, _runnable_config(chat_config))

        assert "LLM response — assistant (5 chars, input_tokens=12, output_tokens=34" in caplog.text
        assert (
            "LLM response — cumulative token usage (input_tokens=17, output_tokens=40, "
            "cache_read_tokens=0, cache_write_tokens=0)"
        ) in caplog.text
        assert result["metadata"]["input_tokens"] == 17
        assert result["metadata"]["output_tokens"] == 40
        # The mock reports no input_token_details, so no cache keys appear.
        assert "cache_read_tokens" not in result["metadata"]
        assert result["messages"][-1]["metadata"]["usage"] == {"input_tokens": 12, "output_tokens": 34}


class TestCacheUsageParsing:
    """XMGPLAT-11867: prompt-cache counts from ``usage_metadata["input_token_details"]``."""

    def test_cache_read_and_creation_are_reported_as_subsets_of_input(self):
        ai_message = _ai_message()
        ai_message.usage_metadata = {
            "input_tokens": 3040,
            "output_tokens": 7,
            "input_token_details": {"cache_read": 2500, "cache_creation": 500},
        }
        usage = _from_langchain_message(ai_message)["metadata"]["usage"]
        assert usage == {
            "input_tokens": 3040,
            "output_tokens": 7,
            "cache_read_tokens": 2500,
            "cache_write_tokens": 500,
        }

    def test_ttl_breakdown_counts_as_cache_writes(self):
        # langchain-aws zeroes cache_creation when Bedrock reports cacheDetails.
        ai_message = _ai_message()
        ai_message.usage_metadata = {
            "input_tokens": 1200,
            "output_tokens": 3,
            "input_token_details": {
                "cache_read": 0,
                "cache_creation": 0,
                "ephemeral_5m_input_tokens": 100,
                "ephemeral_1h_input_tokens": 1000,
            },
        }
        usage = _from_langchain_message(ai_message)["metadata"]["usage"]
        assert usage["cache_read_tokens"] == 0
        assert usage["cache_write_tokens"] == 1100

    def test_missing_or_malformed_details_are_ignored(self):
        for details in (None, {}, "nope"):
            ai_message = _ai_message()
            ai_message.usage_metadata = {"input_tokens": 1, "output_tokens": 2, "input_token_details": details}
            assert _from_langchain_message(ai_message)["metadata"]["usage"] == {"input_tokens": 1, "output_tokens": 2}

        ai_message = _ai_message()
        ai_message.usage_metadata = {
            "input_tokens": 1,
            "output_tokens": 2,
            "input_token_details": {"cache_read": None, "cache_creation": True},
        }
        usage = _from_langchain_message(ai_message)["metadata"]["usage"]
        assert (usage["cache_read_tokens"], usage["cache_write_tokens"]) == (0, 0)

    @pytest.mark.asyncio
    async def test_cache_tokens_accumulate_across_tool_rounds(self):
        chat_config = _config(model_id="us.anthropic.claude-sonnet-5")
        llm = MagicMock()
        ai_message = _ai_message()
        ai_message.usage_metadata = {
            "input_tokens": 2000,
            "output_tokens": 10,
            "input_token_details": {"cache_read": 1500, "cache_creation": 400},
        }
        llm.ainvoke = AsyncMock(return_value=ai_message)
        state = _state()
        state["metadata"] = {
            "input_tokens": 1000,
            "output_tokens": 5,
            "cache_read_tokens": 0,
            "cache_write_tokens": 900,
        }

        with patch("autolangchat.graph.nodes.llm_call._build_llm", return_value=llm):
            result = await llm_call_node(state, _runnable_config(chat_config))

        assert result["metadata"]["input_tokens"] == 3000
        assert result["metadata"]["cache_read_tokens"] == 1500
        assert result["metadata"]["cache_write_tokens"] == 1300


class TestTruncatedEmptyResponseFallback:
    """XMGPLAT-11208 follow-up: a model can exhaust its entire max_tokens
    budget on hidden reasoning before emitting any visible text (observed
    with reasoning-style models like claude-sonnet-5), returning an empty
    message with no indication to the end user of what happened. When that
    happens, the empty content is replaced with a friendly explanation."""

    @pytest.mark.asyncio
    async def test_empty_response_with_max_tokens_gets_a_friendly_message(self):
        from autolangchat.graph.nodes.llm_call import _TRUNCATED_EMPTY_RESPONSE_MESSAGE

        chat_config = _config(model_id="us.anthropic.claude-sonnet-5")
        llm = MagicMock()
        llm.ainvoke = AsyncMock(return_value=_ai_message(content="", stop_reason="max_tokens"))

        with patch("autolangchat.graph.nodes.llm_call._build_llm", return_value=llm):
            result = await llm_call_node(_state(), _runnable_config(chat_config))

        assert result["messages"][-1]["content"] == _TRUNCATED_EMPTY_RESPONSE_MESSAGE
        assert result["metadata"]["truncated_empty_response"] is True

    @pytest.mark.asyncio
    async def test_empty_response_fallback_logs_at_info_level(self, caplog):
        chat_config = _config(model_id="us.anthropic.claude-sonnet-5")
        llm = MagicMock()
        llm.ainvoke = AsyncMock(return_value=_ai_message(content="", stop_reason="max_tokens"))

        with patch("autolangchat.graph.nodes.llm_call._build_llm", return_value=llm):
            with caplog.at_level(logging.INFO, logger="autolangchat.graph.nodes.llm_call"):
                await llm_call_node(_state(), _runnable_config(chat_config))

        info_records = [r for r in caplog.records if r.levelno == logging.INFO]
        assert any("placeholder" in record.message for record in info_records)

    @pytest.mark.asyncio
    async def test_non_empty_response_with_max_tokens_is_left_untouched(self):
        chat_config = _config(model_id="us.anthropic.claude-sonnet-5")
        llm = MagicMock()
        llm.ainvoke = AsyncMock(return_value=_ai_message(content="partial answer", stop_reason="max_tokens"))

        with patch("autolangchat.graph.nodes.llm_call._build_llm", return_value=llm):
            result = await llm_call_node(_state(), _runnable_config(chat_config))

        assert result["messages"][-1]["content"] == "partial answer"
        assert "truncated_empty_response" not in result["metadata"]

    @pytest.mark.asyncio
    async def test_empty_response_with_normal_stop_reason_is_left_untouched(self):
        chat_config = _config(model_id="us.anthropic.claude-sonnet-5")
        llm = MagicMock()
        llm.ainvoke = AsyncMock(return_value=_ai_message(content="", stop_reason="end_turn"))

        with patch("autolangchat.graph.nodes.llm_call._build_llm", return_value=llm):
            result = await llm_call_node(_state(), _runnable_config(chat_config))

        assert result["messages"][-1]["content"] == ""
        assert "truncated_empty_response" not in result["metadata"]


class TestUnexecutedToolCallDetection:
    """XMGPLAT-11193 follow-up: a model (observed with Llama 3.3) can emit a
    tool call as plain response text instead of Bedrock executing it as a
    structured toolUse block. It must be recovered into a real tool call so
    the graph routes to the tools node -- the behaviour the pre-LangGraph
    LlamaParser provided via regex -- not returned as the final answer."""

    def _tool(self, name: str) -> MagicMock:
        tool = MagicMock()
        tool.name = name
        return tool

    def test_extracts_bare_json(self):
        from autolangchat.graph.nodes.llm_call import _extract_json_object

        assert _extract_json_object('{"name": "x", "parameters": {}}') == {"name": "x", "parameters": {}}

    def test_extracts_json_wrapped_in_prose(self):
        from autolangchat.graph.nodes.llm_call import _extract_json_object

        text = 'Sure, calling it now: {"name": "x", "parameters": {"a": 1}} done.'
        assert _extract_json_object(text) == {"name": "x", "parameters": {"a": 1}}

    def test_returns_none_for_plain_text(self):
        from autolangchat.graph.nodes.llm_call import _extract_json_object

        assert _extract_json_object("Here is your workload analysis report.") is None

    def test_detects_matching_tool_call_shape(self):
        from autolangchat.graph.nodes.llm_call import _recover_tool_calls_from_text

        content = '{"type": "function", "name": "download_file", "parameters": {"job_id": "abc"}}'
        recovered = _recover_tool_calls_from_text(content, {"download_file"})
        assert len(recovered) == 1
        assert recovered[0]["name"] == "download_file"
        assert recovered[0]["args"] == {"job_id": "abc"}
        assert recovered[0]["type"] == "tool_call"
        assert recovered[0]["id"]

    def test_recovers_openai_style_arguments_key(self):
        from autolangchat.graph.nodes.llm_call import _recover_tool_calls_from_text

        content = '{"name": "download_file", "arguments": {"job_id": "abc"}}'
        recovered = _recover_tool_calls_from_text(content, {"download_file"})
        assert recovered[0]["args"] == {"job_id": "abc"}

    def test_recovers_arguments_encoded_as_json_string(self):
        from autolangchat.graph.nodes.llm_call import _recover_tool_calls_from_text

        content = '{"name": "download_file", "arguments": "{\\"job_id\\": \\"abc\\"}"}'
        recovered = _recover_tool_calls_from_text(content, {"download_file"})
        assert recovered[0]["args"] == {"job_id": "abc"}

    def test_recovered_ids_are_unique(self):
        from autolangchat.graph.nodes.llm_call import _recover_tool_calls_from_text

        content = (
            '[{"type": "function", "name": "download_file", "parameters": {"f": "a"}},'
            ' {"type": "function", "name": "download_file", "parameters": {"f": "b"}}]'
        )
        recovered = _recover_tool_calls_from_text(content, {"download_file"})
        assert len(recovered) == 2
        assert recovered[0]["id"] != recovered[1]["id"]

    def test_ignores_json_naming_an_unbound_tool(self):
        from autolangchat.graph.nodes.llm_call import _recover_tool_calls_from_text

        content = '{"type": "function", "name": "some_other_tool", "parameters": {}}'
        assert _recover_tool_calls_from_text(content, {"download_file"}) == []

    def test_ignores_json_without_parameters_or_type_marker(self):
        from autolangchat.graph.nodes.llm_call import _recover_tool_calls_from_text

        # A dict that merely happens to have a "name" key matching a tool
        # name, with no function-call-shaped markers, shouldn't be recovered.
        assert _recover_tool_calls_from_text('{"name": "download_file"}', {"download_file"}) == []

    def test_ignores_plain_text(self):
        from autolangchat.graph.nodes.llm_call import _recover_tool_calls_from_text

        assert _recover_tool_calls_from_text("Just a normal answer.", {"download_file"}) == []

    def test_no_bound_tools_never_matches(self):
        from autolangchat.graph.nodes.llm_call import _recover_tool_calls_from_text

        content = '{"type": "function", "name": "download_file", "parameters": {}}'
        assert _recover_tool_calls_from_text(content, set()) == []

    @pytest.mark.asyncio
    async def test_llm_call_node_recovers_leaked_tool_call_text(self):
        chat_config = _config(model_id=LLAMA_3_3, fallback_model=None)
        chat_config.langchain_tools = [self._tool("download_file")]
        leaked = _ai_message('{"type": "function", "name": "download_file", "parameters": {"job_id": "x"}}')
        llm = MagicMock()
        llm.ainvoke = AsyncMock(return_value=leaked)

        with patch("autolangchat.graph.nodes.llm_call._build_llm", return_value=llm):
            result = await llm_call_node(_state(), _runnable_config(chat_config))

        last = result["messages"][-1]
        assert len(last["tool_calls"]) == 1
        assert last["tool_calls"][0]["name"] == "download_file"
        assert last["tool_calls"][0]["args"] == {"job_id": "x"}
        # The raw JSON must not survive as the visible answer.
        assert last["content"] == ""
        assert result["metadata"]["recovered_text_tool_calls"] == 1

    @pytest.mark.asyncio
    async def test_recovered_tool_call_routes_to_tools_node(self):
        from autolangchat.graph.routing import should_continue

        chat_config = _config(model_id=LLAMA_3_3, fallback_model=None)
        chat_config.langchain_tools = [self._tool("download_file")]
        leaked = _ai_message('{"type": "function", "name": "download_file", "parameters": {"job_id": "x"}}')
        llm = MagicMock()
        llm.ainvoke = AsyncMock(return_value=leaked)

        with patch("autolangchat.graph.nodes.llm_call._build_llm", return_value=llm):
            result = await llm_call_node(_state(), _runnable_config(chat_config))

        assert should_continue({"messages": result["messages"]}) == "tools"

    @pytest.mark.asyncio
    async def test_llm_call_node_passes_through_real_tool_calls(self):
        chat_config = _config(model_id=LLAMA_3_3, fallback_model=None)
        chat_config.langchain_tools = [self._tool("download_file")]
        ai_msg = _ai_message('{"type": "function", "name": "download_file", "parameters": {}}')
        ai_msg.tool_calls = [{"id": "1", "name": "download_file", "args": {"job_id": "x"}}]
        llm = MagicMock()
        llm.ainvoke = AsyncMock(return_value=ai_msg)

        with patch("autolangchat.graph.nodes.llm_call._build_llm", return_value=llm):
            result = await llm_call_node(_state(), _runnable_config(chat_config))

        assert result["messages"][-1]["tool_calls"] == ai_msg.tool_calls

    @pytest.mark.asyncio
    async def test_llm_call_node_passes_through_normal_text_answers(self):
        chat_config = _config(model_id=LLAMA_3_3, fallback_model=None)
        chat_config.langchain_tools = [self._tool("download_file")]
        llm = MagicMock()
        llm.ainvoke = AsyncMock(return_value=_ai_message("The workload is compute-bound."))

        with patch("autolangchat.graph.nodes.llm_call._build_llm", return_value=llm):
            result = await llm_call_node(_state(), _runnable_config(chat_config))

        assert result["messages"][-1]["content"] == "The workload is compute-bound."


@pytest.mark.parametrize(
    "content,text",
    [
        ("plain", "plain"),
        ([{"type": "text", "text": "a", "index": 0}, {"type": "text", "text": "b"}], "ab"),
        (["x", {"type": "text", "text": "y"}], "xy"),
        ([{"type": "reasoning_content", "reasoning_content": {"text": "thinking"}}, {"type": "tool_use"}], ""),
        ([], ""),
        (None, ""),
    ],
)
def test_streamed_chunk_text_comes_from_string_content_or_text_blocks(content, text):
    assert _chunk_text(SimpleNamespace(content=content)) == text
