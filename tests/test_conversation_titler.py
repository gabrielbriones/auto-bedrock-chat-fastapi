"""Unit tests for conversation auto-title generation.

Covers ``generate_conversation_title``:

  (a) returns the truncated first-user-message fallback when ``llm_client``
      is ``None``;
  (b) calls the LLM with the configured system prompt and returns its
      (sanitized) output on success;
  (c) strips surrounding quotes and collapses whitespace/newlines from LLM
      output;
  (d) falls back to the truncated first message when the LLM call raises;
  (e) falls back to a generic default when there are no user messages at all;
  (f) caps overlong LLM output at the safety-net length.

Also covers ``WebSocketChatHandler._build_title_llm_client``, which builds the
client through the provider registry (XMGPLAT-11854).
"""

from unittest.mock import MagicMock, patch

from autolangchat.conversation_titler import _TITLE_SYSTEM_PROMPT, generate_conversation_title
from autolangchat.usage.ledger import UsageLedger

from ._autolangchat_imports import clear_stale_stub_modules


class _FakeAIMessage:
    def __init__(self, content, usage_metadata=None):
        self.content = content
        self.usage_metadata = usage_metadata


class _FakeLLM:
    def __init__(self, response_content, usage_metadata=None):
        self.response_content = response_content
        self.usage_metadata = usage_metadata
        self.calls = []

    async def ainvoke(self, messages):
        self.calls.append(messages)
        return _FakeAIMessage(self.response_content, self.usage_metadata)


class _FailingLLM:
    async def ainvoke(self, messages):
        raise RuntimeError("boom")


def _messages():
    return [
        {"role": "user", "content": "How do I configure the SSO okta integration for our chat plugin?"},
        {"role": "assistant", "content": "You need to set AUTOCHAT_SSO_PROVIDER=okta and a few env vars..."},
    ]


def _expected_fallback():
    first_user_content = _messages()[0]["content"]
    return first_user_content[:50] + "..."


async def test_returns_fallback_when_llm_client_is_none():
    title = await generate_conversation_title(None, _messages())
    assert title == _expected_fallback()


async def test_generates_title_from_llm_and_uses_system_prompt():
    llm = _FakeLLM("Configuring Okta SSO Integration")
    title = await generate_conversation_title(llm, _messages())
    assert title == "Configuring Okta SSO Integration"

    assert len(llm.calls) == 1
    lc_messages = llm.calls[0]
    assert lc_messages[0].content == _TITLE_SYSTEM_PROMPT


async def test_strips_quotes_and_collapses_whitespace():
    llm = _FakeLLM('"Okta   SSO\nSetup Guide"')
    title = await generate_conversation_title(llm, _messages())
    assert title == "Okta SSO Setup Guide"


async def test_handles_structured_claude_style_content_blocks():
    llm = _FakeLLM([{"type": "text", "text": "Okta SSO Configuration Help"}])
    title = await generate_conversation_title(llm, _messages())
    assert title == "Okta SSO Configuration Help"


async def test_falls_back_when_llm_raises():
    title = await generate_conversation_title(_FailingLLM(), _messages())
    assert title == _expected_fallback()


async def test_falls_back_to_default_when_no_user_messages():
    title = await generate_conversation_title(_FakeLLM("whatever"), [])
    assert title == "New Conversation"


async def test_caps_overlong_llm_output():
    llm = _FakeLLM("A" * 200)
    title = await generate_conversation_title(llm, _messages())
    assert len(title) <= 83  # 80-char cap + "..."
    assert title.endswith("...")


async def test_records_title_usage_in_the_turn_ledger():
    ledger = UsageLedger("turn-1")
    llm = _FakeLLM("Okta SSO Setup", usage_metadata={"input_tokens": 90, "output_tokens": 6})

    await generate_conversation_title(llm, _messages(), usage_ledger=ledger, model_id="anthropic.title-model")

    (event,) = ledger.events
    assert (event.turn_id, event.purpose, event.model_id) == ("turn-1", "title", "anthropic.title-model")
    assert (event.input_tokens, event.output_tokens) == (90, 6)


async def test_failed_title_call_records_nothing():
    ledger = UsageLedger("turn-1")

    await generate_conversation_title(_FailingLLM(), _messages(), usage_ledger=ledger, model_id="anthropic.m")

    assert ledger.events == []


def _title_client_handler(**config_overrides):
    clear_stale_stub_modules()
    from autolangchat.config import ChatConfig
    from autolangchat.websocket_handler import WebSocketChatHandler

    handler = object.__new__(WebSocketChatHandler)
    handler.config = ChatConfig().model_copy(update=config_overrides)
    return handler


def test_title_client_is_built_by_the_model_provider_with_legacy_kwargs():
    from autolangchat.model_capabilities import build_bedrock_kwargs

    handler = _title_client_handler(conversation_title_model_id="meta.llama3-3-70b-instruct-v1:0", temperature=0.4)

    with patch("langchain_aws.ChatBedrockConverse") as mock_cls:
        client = handler._build_title_llm_client()

    assert client is mock_cls.return_value
    assert mock_cls.call_args.kwargs == build_bedrock_kwargs(
        "meta.llama3-3-70b-instruct-v1:0", handler.config, max_tokens=60, temperature=None, top_p=None
    )


def test_title_client_falls_back_to_none_when_construction_fails():
    handler = _title_client_handler()

    with patch("langchain_aws.ChatBedrockConverse", side_effect=RuntimeError("no credentials")):
        assert handler._build_title_llm_client() is None


def test_the_title_uses_the_model_of_the_turn_unless_one_is_configured():
    handler = _title_client_handler()
    assert handler._title_model_id("token_factory:glm-5.3-flash") == "token_factory:glm-5.3-flash"
    assert handler._title_model_id() == handler.config.model_id

    configured = _title_client_handler(conversation_title_model_id="meta.llama3-3-70b-instruct-v1:0")
    assert configured._title_model_id("token_factory:glm-5.3-flash") == "meta.llama3-3-70b-instruct-v1:0"


def test_the_title_client_is_built_for_the_given_model():
    handler = _title_client_handler()
    registry = MagicMock()

    with patch("autolangchat.websocket_handler.get_provider_registry", return_value=registry):
        client = handler._build_title_llm_client("token_factory:glm-5.3-flash")

    assert client is registry.build_chat_model.return_value
    assert registry.build_chat_model.call_args.args[0] == "token_factory:glm-5.3-flash"


def test_titles_can_be_turned_off_without_calling_any_model():
    handler = _title_client_handler(conversation_title_enabled=False)

    with patch("autolangchat.websocket_handler.get_provider_registry") as registry:
        assert handler._build_title_llm_client("anything") is None

    registry.assert_not_called()


async def test_a_turned_off_title_is_the_start_of_the_first_message():
    title = await generate_conversation_title(None, [{"role": "user", "content": "hello there"}])
    assert title == "hello there"
