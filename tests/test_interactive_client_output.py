"""The example WebSocket client prints a streamed reply once, growing in place, not once per frame."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "examples" / "websockets" / "interactive.py"


@pytest.fixture
def client():
    # Loaded by path: the folder is named like the ``websockets`` package it imports.
    spec = importlib.util.spec_from_file_location("interactive_example", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.WebSocketChatClient(module.WebSocketConfig(endpoint="ws://localhost/ws"))


def _typing(text: str) -> dict:
    return {"type": "typing", "message": text}


def test_streamed_text_is_printed_once_and_the_final_answer_is_not_repeated(client, capsys):
    for frame in ("AI is thinking...", "AI is thinking...", "Hello", "Hello!", "Hello! How are you?"):
        client.on_message(_typing(frame))
    client.on_message({"type": "ai_response", "message": "Hello! How are you?"})

    assert capsys.readouterr().out == "✍️  AI is thinking...\n✍️  Hello! How are you?\n"


def test_multiline_text_streams_without_repeating_earlier_lines(client, capsys):
    for frame in ("Intro:\n", "Intro:\n\n-", "Intro:\n\n- one"):
        client.on_message(_typing(frame))
    client.on_message({"type": "ai_response", "message": "Intro:\n\n- one"})

    assert capsys.readouterr().out == "✍️  Intro:\n\n- one\n"


def test_a_tool_notice_starts_a_new_line_and_a_different_final_answer_is_printed(client, capsys):
    client.on_message(_typing("Calling get_jobs... (1/1)"))
    client.on_message({"type": "ai_response", "message": "There are 3 jobs.", "tool_calls": [{}]})

    out = capsys.readouterr().out
    assert out == "✍️  Calling get_jobs... (1/1)\n\n🤖 Assistant: There are 3 jobs.\n   Tool calls: 1\n"


def test_other_messages_end_the_streamed_line(client, capsys):
    client.on_message(_typing("partial"))
    client.on_message({"type": "conversation_created", "conversation_id": "c1"})

    assert capsys.readouterr().out.startswith("✍️  partial\n📨 conversation_created:")
