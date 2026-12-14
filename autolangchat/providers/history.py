"""Make a stored conversation safe to replay on another provider.

History is checkpointed in the internal dict format, but a message produced by
one provider can still carry that provider's specifics: content blocks such as
Bedrock ``cachePoint``, reasoning/thinking or ``toolUse`` blocks, provider
metadata on tool calls and results, and tool-call ids or argument shapes
another API rejects (OpenAI caps ids at 40 characters). When the conversation
continues on a different provider those are stripped or converted here, on a
copy used only to build the request; the checkpoint itself is never changed.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from .selection import provider_of

# Accepted by Bedrock (toolUseId) and OpenAI (tool_call_id) alike.
_PORTABLE_TOOL_CALL_ID = re.compile(r"[A-Za-z0-9_-]{1,40}")

# Tool-result keys the request builder reads; the rest is provider or app metadata.
_TOOL_RESULT_KEYS = ("tool_call_id", "name", "result", "error")


def _text_of(content: Any) -> Any:
    """Plain text of a content-block list; non-text blocks (cache points, reasoning, tool use) are dropped."""
    if not isinstance(content, list):
        return content
    parts = []
    for block in content:
        if isinstance(block, str):
            parts.append(block)
        elif isinstance(block, dict) and block.get("type", "text") == "text" and isinstance(block.get("text"), str):
            parts.append(block["text"])
    return "".join(parts)


def _portable_id(tool_call_id: Any, ids: dict[str, str]) -> Any:
    if not isinstance(tool_call_id, str) or _PORTABLE_TOOL_CALL_ID.fullmatch(tool_call_id):
        return tool_call_id
    if tool_call_id not in ids:
        ids[tool_call_id] = "call_" + hashlib.sha256(tool_call_id.encode()).hexdigest()[:24]
    return ids[tool_call_id]


def _portable_args(args: Any) -> dict:
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except ValueError:
            return {}
    return args if isinstance(args, dict) else {}


def _portable_tool_call(tool_call: dict, ids: dict[str, str]) -> dict:
    return {
        "name": tool_call.get("name", ""),
        "args": _portable_args(tool_call.get("args", tool_call.get("arguments"))),
        "id": _portable_id(tool_call.get("id"), ids),
        "type": "tool_call",
    }


def _portable_tool_result(result: Any, ids: dict[str, str]) -> Any:
    if not isinstance(result, dict):
        return result
    portable = {key: result[key] for key in _TOOL_RESULT_KEYS if key in result}
    portable["tool_call_id"] = _portable_id(result.get("tool_call_id") or result.get("tool_use_id"), ids)
    return portable


def _is_foreign(message: dict, provider_id: str) -> bool:
    model_id = (message.get("metadata") or {}).get("model_id")
    return message.get("role") == "assistant" and isinstance(model_id, str) and provider_of(model_id) != provider_id


def sanitize_history_for_provider(messages: list[dict], provider_id: str) -> list[dict]:
    """``messages`` ready to send to ``provider_id``.

    Unchanged (the same list) unless an assistant message was produced by
    another provider (per its ``metadata["model_id"]``; messages without one
    count as this provider's). Otherwise every message is converted: content
    becomes plain text, tool calls keep only ``name``/``args``/``id``/``type``
    with ids every provider accepts, and tool results keep only the fields the
    request needs, following the renamed ids.
    """
    if not any(_is_foreign(message, provider_id) for message in messages):
        return messages

    ids: dict[str, str] = {}
    sanitized = []
    for message in messages:
        message = {**message, "content": _text_of(message.get("content", ""))}
        if message.get("tool_calls"):
            message["tool_calls"] = [
                _portable_tool_call(call, ids) for call in message["tool_calls"] if isinstance(call, dict)
            ]
        if message.get("tool_results"):
            message["tool_results"] = [_portable_tool_result(result, ids) for result in message["tool_results"]]
        sanitized.append(message)
    return sanitized
