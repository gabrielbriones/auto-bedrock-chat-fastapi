"""LLM call node — builds the chat model through the provider registry.

Replaces the old BedrockClient + parser pipeline.
Token usage (input_tokens, output_tokens) is available on the returned
AIMessage.usage_metadata — this is the token tracking unlock from the
migration plan.

Streaming: chunks are forwarded to the on_progress callback so the client
receives typing indicators while the LLM is generating.

Fallback model: if the primary model raises a context-window error,
the node retries once with config.fallback_model (if configured).

Provider retry: when the provider maps an error to another model to try
(``ModelProvider.retry_ref_for_error``; Bedrock's inference-profile retry,
where a bare foundation-model id must be re-sent as a region-prefixed id),
the node retries once with that model.
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional

from langchain_core.runnables import RunnableConfig

from ...artifacts import ArtifactError
from ...context_budget import estimate_message_tokens, family_for_model
from ...exceptions import ContextWindowExceededError, ModelInvocationError
from ...message_preprocessor import MessagePreprocessor
from ...model_capabilities import DEFAULT_READ_TIMEOUT
from ...prompt_caching import apply_cache_points, prompt_caching_active, system_prefix_chars
from ...providers import ChatModelParams, ModelProvider, ModelRef, ResponseInfo, get_provider_registry
from ...providers.base import normalize_usage
from ...providers.bedrock import INFERENCE_PROFILE_REQUIRED_PHRASE, normalize_apostrophes
from ...providers.history import sanitize_history_for_provider
from ...providers.selection import fallback_model_for, provider_of
from ..state import ChatState
from ..tools.artifact_tools import GREP_CONTENT, READ_CONTENT_RANGE, artifact_tools_bound
from .preprocess import prepare_message_artifacts

logger = logging.getLogger(__name__)

# Multiplier applied to all truncation thresholds when retrying after a
# context-window error (see MessagePreprocessor.preprocess_messages'
# threshold_factor). 0.5 halves every threshold/target for one aggressive
# re-truncation pass before falling back to a different model.
_EMERGENCY_TRUNCATION_THRESHOLD_FACTOR = 0.5

# Bedrock Converse stopReason values that represent a normal, expected end of
# generation -- the model finished its answer ("end_turn") or is pausing to
# make a tool call ("tool_use"). Any other stopReason ("max_tokens",
# "stop_sequence", "content_filtered", "guardrail_intervened", etc.) means
# generation was cut short for a reason the caller didn't ask for, which is
# worth a WARNING so it's visible in logs without having to inspect
# graph_result["metadata"]["stop_reason"] directly (XMGPLAT-11208).
_EXPECTED_STOP_REASONS = {"end_turn", "tool_use"}

# Shown to the end user in place of a blank message when a model exhausts its
# entire max_tokens budget without emitting any visible text -- e.g.
# reasoning-style models (claude-sonnet-5) spending the whole budget on
# hidden reasoning. Without this, the turn silently looks like the assistant
# said nothing (XMGPLAT-11208).
_TRUNCATED_EMPTY_RESPONSE_MESSAGE = (
    "I wasn't able to generate a response before running out of output tokens. "
    "Please try increasing the max tokens setting and asking again."
)


def _extract_json_object(text: str) -> Any:
    """Best-effort ``json.loads`` of ``text``, tolerating leading/trailing
    prose around a single JSON object/array (some models wrap a tool-call
    attempt in a sentence or code fence instead of returning bare JSON).

    Returns ``None`` when no JSON object/array could be parsed.
    """
    stripped = text.strip().strip("`").strip()
    for candidate in (stripped, text):
        try:
            return json.loads(candidate)
        except (ValueError, TypeError):
            pass
    start = min((i for i in (stripped.find("{"), stripped.find("[")) if i != -1), default=-1)
    end = max(stripped.rfind("}"), stripped.rfind("]"))
    if start == -1 or end == -1 or end <= start:
        return None
    try:
        return json.loads(stripped[start : end + 1])
    except (ValueError, TypeError):
        return None


def _coerce_tool_args(candidate: Dict[str, Any]) -> Dict[str, Any]:
    """Pull the argument mapping out of a text-emitted tool call, tolerating
    both the ``parameters`` (Llama/Bedrock) and ``arguments`` (OpenAI) keys
    and an arguments value that is itself a JSON *string* rather than an
    object. Returns ``{}`` when nothing usable is present -- a tool call with
    no arguments is still a valid call.
    """
    args = candidate.get("parameters")
    if args is None:
        args = candidate.get("arguments")
    if isinstance(args, str):
        decoded = _extract_json_object(args)
        args = decoded if isinstance(decoded, dict) else {}
    return args if isinstance(args, dict) else {}


def _recover_tool_calls_from_text(content: Any, tool_names: set) -> List[Dict[str, Any]]:
    """Recover tool calls that the model emitted as plain response *text*
    instead of Bedrock returning them as structured ``toolUse`` blocks.

    Meta's Llama models are fine-tuned to emit tool calls as bare JSON --
    ``{"type": "function", "name": "download_file", "parameters": {...}}`` --
    and Bedrock's Converse implementation does not reliably translate that
    into a ``toolUse`` content block. When it doesn't, ``AIMessage.tool_calls``
    stays empty, ``routing.should_continue()`` ends the turn, and the raw JSON
    is shown to the user as if it were the final answer (XMGPLAT-11193).

    This is the same recovery the pre-LangGraph ``LlamaParser`` performed with
    a regex over the raw completion; it is reinstated here as a model-family-
    agnostic fallback on top of the Converse API. Only called when
    ``tool_calls`` is already empty and tools were bound for this turn.

    Matching is deliberately narrow -- the parsed object (or an item of a
    parsed list) must be a dict whose ``name`` matches one of the tools
    actually bound for this call, and it must carry a
    ``parameters``/``arguments`` key or an explicit ``"type": "function"``
    marker -- so a model legitimately discussing or returning JSON that merely
    mentions a tool by name isn't misread as a call.

    Returns LangChain-style tool-call dicts (``name``/``args``/``id``/``type``),
    or an empty list when nothing recoverable is found.
    """
    if not isinstance(content, str) or not tool_names:
        return []
    parsed = _extract_json_object(content)
    candidates = parsed if isinstance(parsed, list) else [parsed]
    recovered: List[Dict[str, Any]] = []
    for candidate in candidates:
        if not isinstance(candidate, dict):
            continue
        name = candidate.get("name")
        if name not in tool_names:
            continue
        if not (candidate.get("type") == "function" or "parameters" in candidate or "arguments" in candidate):
            continue
        recovered.append(
            {
                "name": name,
                "args": _coerce_tool_args(candidate),
                "id": f"recovered-{uuid.uuid4()}",
                "type": "tool_call",
            }
        )
    return recovered


def _wrap_model_invocation_error(
    model_id: str, exc: Exception, chat_config: Any, provider: Optional[ModelProvider] = None
) -> ModelInvocationError:
    """Wrap a raw provider exception (Bedrock/langchain-aws, OpenAI SDK, ...) into a ``ModelInvocationError``
    with a clear, specific, user-facing message -- instead of letting a bare
    ``ValidationException`` bubble up to be flattened into the generic
    "I'm having trouble with the AI model" bucket in
    ``AutoLangChatWebSocketHandler._create_error_response()``.

    The reason goes through the provider's ``redact_error`` so credentials a backend echoes never reach users.
    """
    display_name = (
        chat_config.get_model_display_name(model_id) if hasattr(chat_config, "get_model_display_name") else model_id
    )
    reason = provider.redact_error(exc) if provider is not None else str(exc)
    hint = ""
    is_bedrock = provider is None or provider.type == "bedrock"
    if is_bedrock and INFERENCE_PROFILE_REQUIRED_PHRASE in normalize_apostrophes(reason.lower()):
        hint = (
            " This model can only be invoked through a cross-region inference "
            "profile ID (e.g. a 'us.' prefix), not the bare model ID -- it "
            "should be removed from the provider's available_models / the settings "
            "sidebar catalog until a working profile ID is available."
        )
    message = f"Model '{display_name}' ({model_id}) rejected the request: {reason}.{hint}"
    return ModelInvocationError(message, model_id=model_id, reason=reason)


def _artifact_marker(msg: Dict, what: str) -> str:
    """Text telling the model which handle holds this message's archived copy."""
    handle = (msg.get("metadata") or {}).get("artifact_handle")
    if not isinstance(handle, str) or not handle:
        return ""
    return (
        f"\n\n[Archived: the full {what} is stored as artifact handle {handle}. "
        f"To read exact parts of it, call {READ_CONTENT_RANGE} or {GREP_CONTENT} with this handle. "
        "If they report artifact_unavailable, the copy has expired.]"
    )


def _to_langchain_messages(message_dicts: List[Dict], *, artifact_markers: bool = False) -> List[Any]:
    """Convert internal dict messages to LangChain BaseMessage objects.

    With ``artifact_markers``, messages archived under a handle get a trailing
    note naming it. The note is added here, after any truncation, so it never
    changes the stored or checkpointed content and cannot be truncated away.
    """
    from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

    lc_messages = []

    for msg in message_dicts:
        role = msg.get("role", "user")
        content = msg.get("content", "")

        if role == "system":
            lc_messages.append(SystemMessage(content=content))
        elif role == "user":
            if artifact_markers and isinstance(content, str):
                content += _artifact_marker(msg, "message")
            lc_messages.append(HumanMessage(content=content))
        elif role == "assistant":
            tool_calls = msg.get("tool_calls") or []
            lc_messages.append(AIMessage(content=content, tool_calls=tool_calls))
        elif role == "tool":
            tool_results = msg.get("tool_results") or []
            marker = _artifact_marker(msg, "tool output of this step") if artifact_markers else ""
            for tr in tool_results:
                lc_messages.append(
                    ToolMessage(
                        content=str(tr.get("result") or tr.get("error", "")) + marker,
                        tool_call_id=tr.get("tool_call_id", ""),
                        name=tr.get("name", ""),
                    )
                )
    return lc_messages


def _prepare_lc_messages(message_dicts: List[Dict], chat_config: Any, model_id: str) -> List[Any]:
    """LangChain messages for one call to ``model_id``, with prompt-cache
    checkpoints when caching is active for that model (unchanged otherwise).

    History written by another provider is sanitized for ``model_id``'s provider first.
    """
    message_dicts = sanitize_history_for_provider(message_dicts, provider_of(model_id))
    lc_messages = _to_langchain_messages(message_dicts, artifact_markers=artifact_tools_bound(chat_config, model_id))
    if prompt_caching_active(chat_config, model_id):
        apply_cache_points(
            lc_messages,
            model_id=model_id,
            ttl=getattr(chat_config, "prompt_cache_ttl", None),
            system_prefix=system_prefix_chars(message_dicts),
            tools=getattr(chat_config, "langchain_tools", None),
        )
    return lc_messages


def _from_langchain_message(
    ai_msg: Any, provider: Optional[ModelProvider] = None, ref: Optional[ModelRef] = None
) -> Dict:
    """Convert an AIMessage back to internal dict format.

    Claude Bedrock Converse can return structured content (a list of
    content blocks like ``[{"type": "text", "text": "...", "index": 0}]``).
    We normalise that to a plain string. Usage is normalized by ``provider``.
    """
    raw_content = ai_msg.content
    if isinstance(raw_content, str):
        content = raw_content
    elif isinstance(raw_content, list):
        # Extract text blocks; concatenate in order
        parts = []
        for block in raw_content:
            if isinstance(block, dict):
                parts.append(block.get("text", ""))
            elif isinstance(block, str):
                parts.append(block)
        content = "".join(parts)
    else:
        content = str(raw_content)
    tool_calls = getattr(ai_msg, "tool_calls", []) or []

    usage_metadata = getattr(ai_msg, "usage_metadata", None)
    usage = provider.normalize_usage(usage_metadata) if provider is not None else normalize_usage(usage_metadata)

    response_metadata = getattr(ai_msg, "response_metadata", {}) or {}
    if provider is not None and ref is not None:
        info = provider.response_info(ref, response_metadata)
    else:
        info = ResponseInfo.from_converse(response_metadata)

    return {
        "role": "assistant",
        "content": content,
        "tool_calls": tool_calls,
        "metadata": {
            "message_id": str(uuid.uuid4()),
            "model_id": info.model_id,
            "usage": usage,
            "stop_reason": info.stop_reason,
            "timestamp": datetime.now().isoformat(),
        },
    }


def _build_llm(model_id: str, chat_config: Any):
    """Chat model for ``model_id`` (bare id or ``provider_id:model_id``), built by its provider.

    Sampling parameters come from ``chat_config``; the provider drops the ones
    the model doesn't support and binds ``chat_config.langchain_tools`` when
    the model supports tool calling.
    """
    # chat_config.timeout governs tool-call HTTP timeouts; for generation it
    # is only a floor so large outputs don't hit botocore's 60s default.
    params = ChatModelParams.from_config(
        chat_config, read_timeout=getattr(chat_config, "timeout", None) or DEFAULT_READ_TIMEOUT
    )
    return get_provider_registry(chat_config).build_chat_model(
        model_id, params, getattr(chat_config, "langchain_tools", None)
    )


def _chunk_text(chunk: Any) -> str:
    """The text of a streamed chunk: its string content, or the ``text`` blocks of list content.

    The Responses API (which langchain-openai uses for some OpenAI models) streams text as content blocks;
    reasoning and tool-call blocks carry no answer text and are skipped.
    """
    content = chunk.content
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts = []
    for block in content:
        if isinstance(block, str):
            parts.append(block)
        elif isinstance(block, dict) and block.get("type") == "text":
            parts.append(block.get("text", ""))
    return "".join(parts)


async def _invoke_with_streaming(
    llm: Any,
    lc_messages: List[Any],
    on_progress: Optional[Any],
) -> Any:
    """Invoke the LLM, streaming chunks to on_progress if provided.

    Accumulates chunks and returns the final AIMessage so the rest of
    the node can treat streaming and non-streaming identically.
    """
    if on_progress is None:
        return await llm.ainvoke(lc_messages)

    # Stream and forward chunks as typing indicators
    chunks = []
    async for chunk in llm.astream(lc_messages):
        chunks.append(chunk)
        content_so_far = "".join(_chunk_text(c) for c in chunks)
        if content_so_far:
            try:
                await on_progress(
                    {
                        "type": "typing",
                        "message": content_so_far,
                        "timestamp": datetime.now().isoformat(),
                    }
                )
            except Exception:
                pass  # never let progress errors abort the LLM call

    if not chunks:
        return await llm.ainvoke(lc_messages)

    # Merge chunks into a single AIMessage
    result = chunks[0]
    for chunk in chunks[1:]:
        result = result + chunk
    return result


def _generate_message_preview(content: Any, max_preview_len: int = 100) -> tuple:
    """Return (content_length, preview_string) for debug logging."""
    if isinstance(content, str):
        content_len = len(content)
        preview = content[:max_preview_len].replace("\n", " ")
        if len(content) > max_preview_len:
            preview += "..."
    elif isinstance(content, list):
        content_len = sum(len(str(item)) for item in content)
        text_parts = [
            (
                item.get("text", "")
                if isinstance(item, dict) and item.get("type") == "text"
                else str(item)[:max_preview_len]
            )
            for item in content[:2]
        ]
        preview = " | ".join(text_parts)[:max_preview_len]
        if len(content) > 2 or content_len > max_preview_len:
            preview += "..."
    else:
        content_len = len(str(content))
        preview = str(content)[:max_preview_len] + "..."
    return content_len, preview


def _log_conversation(messages: List[Dict], label: str, family: Optional[str] = None) -> None:
    """Log roles, sizes, token counts/estimates, and role-specific tool details."""
    if not logger.isEnabledFor(logging.DEBUG):
        return
    logger.debug("%s: %d messages", label, len(messages))
    for i, msg in enumerate(messages):
        role = msg.get("role", "unknown")
        content = msg.get("content", "")
        content_len, preview = _generate_message_preview(content)
        if role == "assistant":
            tool_calls = msg.get("tool_calls") or []
            metadata = msg.get("metadata")
            usage = metadata.get("usage") if isinstance(metadata, dict) else None
            usage = usage if isinstance(usage, dict) else {}
            logger.debug(
                "  [%d] %s (%s chars, input_tokens=%s, output_tokens=%s, tool_calls=%d): %s",
                i,
                role,
                f"{content_len:,}",
                usage.get("input_tokens", "unknown"),
                usage.get("output_tokens", "unknown"),
                len(tool_calls),
                preview,
            )
            for j, tc in enumerate(tool_calls):
                logger.debug("      - tool_call[%d] id=%s name=%s", j, tc.get("id"), tc.get("name"))
        elif role == "tool":
            tool_results = msg.get("tool_results") or []
            logger.debug(
                "  [%d] %s (%s chars, estimated_tokens=%d, tool_results=%d): %s",
                i,
                role,
                f"{content_len:,}",
                estimate_message_tokens(msg, family=family),
                len(tool_results),
                preview,
            )
            for j, tr in enumerate(tool_results):
                if not isinstance(tr, dict):
                    continue
                logger.debug(
                    "      - tool_result[%d] name=%s tool_call_id=%s",
                    j,
                    tr.get("name"),
                    tr.get("tool_call_id") or tr.get("tool_use_id"),
                )
        elif role == "user":
            logger.debug(
                "  [%d] %s (%s chars, estimated_tokens=%d): %s",
                i,
                role,
                f"{content_len:,}",
                estimate_message_tokens(msg, family=family),
                preview,
            )
        else:
            logger.debug("  [%d] %s (%s chars): %s", i, role, f"{content_len:,}", preview)


async def llm_call_node(state: ChatState, config: RunnableConfig) -> Dict[str, Any]:
    """Call the LLM and append the assistant response to state messages.

    The model is built by its provider (see :mod:`autolangchat.providers`).  Model ID, temperature,
    max_tokens, and top_p come from the ``ChatConfig`` stored in
    ``config["configurable"]["chat_config"]``.

    Streaming:
        Chunks are forwarded to ``state["on_progress"]`` while the model
        generates, so the client sees incremental typing indicators.

    Context-window error recovery (two safety nets, in order):
        1. Emergency re-truncation: the conversation is re-preprocessed
           with ``threshold_factor=0.5`` (halving every truncation
           threshold/target) and retried once against the *same* model.
           Sets ``metadata["emergency_retruncation_applied"] = True`` as
           soon as re-truncation runs, regardless of whether the retry
           call itself then succeeds (if it doesn't, safety net 2 still
           runs and this flag stays ``True``).
        2. Fallback model: if re-truncation still fails and the turn's
           provider has a fallback model (``fallback_model_for``; never a
           model of another provider), the node retries once
           more with the fallback model and records
           ``metadata["fallback_model_used"] = True``.

    Token usage:
        Surfaced from ``AIMessage.usage_metadata`` into
        ``metadata["usage"]``. ``input_tokens`` includes cached prompt
        tokens; ``cache_read_tokens``/``cache_write_tokens`` (subsets of it,
        from ``input_token_details``) are added when the provider reports
        them, and all four are summed into the top-level turn metadata
        across tool-call rounds.

    Prompt caching:
        When ``chat_config.prompt_caching_enabled`` is on and the model
        supports it, cachePoint blocks are added to the system prompt and the
        newest request boundaries (see :mod:`autolangchat.prompt_caching`).
        Otherwise the request is unchanged.

    Context estimates:
        Preprocessing estimates messages since the last assistant message
        (or system prompt for a new conversation) before primary invocations.
        Retries re-evaluate here because they bypass the preprocessing node.
        Per-message estimates are recorded in ``metadata["message_context_budget"]``.
        Messages above the per-message threshold are handled in the same pass:
        oversized tool results and user messages are replaced by artifact
        markers (see ``graph/tools/spill.py``), and with a live artifact scope
        any other message is copied into the store and tagged with a handle
        without replacing its content.

    Stop reason:
        Bedrock Converse's ``response_metadata["stopReason"]`` (e.g.
        ``end_turn``, ``max_tokens``, ``tool_use``) is surfaced into the
        top-level ``metadata["stop_reason"]`` so callers can distinguish a
        genuine empty response from a truncated one (XMGPLAT-11208). A
        stop_reason other than ``end_turn``/``tool_use`` is logged at
        WARNING level.

    Truncated empty response:
        If ``stop_reason == "max_tokens"`` and the model produced no visible
        text and no tool calls (e.g. a reasoning-style model that spent its
        entire budget on hidden reasoning), the empty ``content`` is
        replaced with a user-facing placeholder message and
        ``metadata["truncated_empty_response"] = True`` is set so callers
        can detect the substitution without string-matching the placeholder
        text. Scoped to ``max_tokens`` only -- other stop reasons that can
        also leave content empty (e.g. ``content_filtered``,
        ``guardrail_intervened``) are left untouched.
    """
    messages: List[Dict] = state.get("messages", [])
    metadata: Dict = dict(state.get("metadata") or {})
    configurable = config.get("configurable") or {}
    on_progress = configurable.get("on_progress")
    usage_ledger = configurable.get("usage_ledger")
    chat_config = configurable.get("chat_config")

    if chat_config is None:
        raise RuntimeError("llm_call_node: chat_config not found in configurable")

    primary_model = chat_config.model_id
    registry = get_provider_registry(chat_config)
    provider, primary_ref = registry.provider_for(primary_model)
    lc_messages = _prepare_lc_messages(messages, chat_config, primary_model)
    fallback_model = fallback_model_for(chat_config)

    _log_conversation(messages, "LLM call — conversation state", family=family_for_model(primary_model))

    # --- Primary call ---
    invocation_model_id = primary_model
    invocation_purpose = "chat"
    try:
        llm = _build_llm(primary_model, chat_config)
        ai_msg = await _invoke_with_streaming(llm, lc_messages, on_progress)
        metadata["fallback_model_used"] = False
    except ArtifactError:
        raise
    except Exception as exc:
        if provider.is_context_overflow(exc):
            # --- Safety net 1: emergency re-truncation, same model ---
            # Re-run preprocessing with all thresholds halved (threshold_factor)
            # and retry the primary model once before switching models.
            logger.warning(
                "Context-window error on %s (%.300s); retrying with emergency re-truncation "
                "(threshold_factor=%s) before considering a fallback model",
                primary_model,
                provider.redact_error(exc),
                _EMERGENCY_TRUNCATION_THRESHOLD_FACTOR,
            )
            try:
                # Renew expired handles on the original history before making
                # the retry-only truncated copy, so checkpoint metadata survives.
                messages, metadata["message_context_budget"] = prepare_message_artifacts(messages, chat_config, config)
                retruncated = await MessagePreprocessor(config=chat_config).preprocess_messages(
                    messages=list(messages),
                    on_progress=on_progress,
                    threshold_factor=_EMERGENCY_TRUNCATION_THRESHOLD_FACTOR,
                )
                # Mark the safety net as applied as soon as re-truncation runs --
                # regardless of whether the subsequent retry call itself succeeds
                # (a failed retry still falls back to safety net 2 having gone
                # through this path, which callers need to be able to observe).
                metadata["emergency_retruncation_applied"] = True
                llm = _build_llm(primary_model, chat_config)
                retruncated, metadata["message_context_budget"] = prepare_message_artifacts(
                    retruncated, chat_config, config
                )
                ai_msg = await _invoke_with_streaming(
                    llm,
                    _prepare_lc_messages(retruncated, chat_config, primary_model),
                    on_progress,
                )
                invocation_purpose = "retry"
                metadata["fallback_model_used"] = False
            except ArtifactError:
                raise
            except Exception as retry_exc:
                if not (fallback_model and provider.is_context_overflow(retry_exc)):
                    logger.error(
                        "Retry of %s after emergency re-truncation failed: %.500s",
                        primary_model,
                        provider.redact_error(retry_exc),
                    )
                    raise ContextWindowExceededError(
                        f"Primary model ({primary_model}) failed even after emergency re-truncation"
                    ) from retry_exc

                # --- Safety net 2: fallback model ---
                logger.warning(
                    "Emergency re-truncation insufficient on %s; retrying with fallback model %s",
                    primary_model,
                    fallback_model,
                )
                try:
                    llm_fb = _build_llm(fallback_model, chat_config)
                    messages, metadata["message_context_budget"] = prepare_message_artifacts(
                        messages, chat_config.model_copy(update={"model_id": fallback_model}), config
                    )
                    ai_msg = await _invoke_with_streaming(
                        llm_fb,
                        _prepare_lc_messages(messages, chat_config, fallback_model),
                        on_progress,
                    )
                    invocation_model_id = fallback_model
                    invocation_purpose = "retry"
                    metadata["fallback_model_used"] = True
                    metadata["fallback_model"] = fallback_model
                except ArtifactError:
                    raise
                except Exception as fb_exc:
                    raise ContextWindowExceededError(
                        f"Primary ({primary_model}), emergency re-truncation, and fallback "
                        f"({fallback_model}) models all failed"
                    ) from fb_exc
        elif (retry_ref := provider.retry_ref_for_error(primary_ref, exc)) is not None:
            # The provider maps this error to another id for the same model
            # (Bedrock: a cross-region inference profile instead of the bare
            # id). The metadata key keeps its Bedrock-era name for callers.
            profile_model_id = registry.key(retry_ref)
            logger.warning(
                "%s was rejected by provider '%s'; retrying as %s",
                primary_model,
                provider.id,
                profile_model_id,
            )
            try:
                llm_profile = _build_llm(profile_model_id, chat_config)
                messages, metadata["message_context_budget"] = prepare_message_artifacts(
                    messages, chat_config.model_copy(update={"model_id": profile_model_id}), config
                )
                ai_msg = await _invoke_with_streaming(llm_profile, lc_messages, on_progress)
                invocation_model_id = profile_model_id
                invocation_purpose = "retry"
                metadata["fallback_model_used"] = False
                metadata["inference_profile_model_id"] = profile_model_id
            except ArtifactError:
                raise
            except Exception as profile_exc:
                logger.error(
                    "Inference-profile retry also failed for %s (tried %s): %s",
                    primary_model,
                    profile_model_id,
                    provider.redact_error(profile_exc),
                )
                raise _wrap_model_invocation_error(primary_model, profile_exc, chat_config, provider) from profile_exc
        else:
            logger.error("LLM call failed for model %s: %s", primary_model, provider.redact_error(exc))
            raise _wrap_model_invocation_error(primary_model, exc, chat_config, provider) from exc

    invocation_provider, invocation_ref = registry.provider_for(invocation_model_id)
    response_dict = _from_langchain_message(ai_msg, invocation_provider, invocation_ref)
    response_model_id = response_dict["metadata"].get("model_id") or invocation_ref.model_id
    provider_prefix = f"{invocation_ref.provider_id}:"
    if not response_model_id.startswith(provider_prefix):
        response_model_id = f"{provider_prefix}{response_model_id}"
    response_dict["metadata"]["model_id"] = registry.key(response_model_id)
    if usage_ledger is not None:
        usage_ledger.record_usage_metadata(
            purpose=invocation_purpose,
            model_id=response_dict["metadata"].get("model_id") or invocation_model_id,
            provider_id=invocation_ref.provider_id,
            usage_metadata=getattr(ai_msg, "usage_metadata", None),
            normalized_usage=response_dict["metadata"].get("usage"),
        )

    # Some models (notably Meta Llama, XMGPLAT-11193) emit a tool call as
    # plain response text -- `{"type": "function", "name": "download_file",
    # "parameters": {...}}` -- instead of Bedrock returning it as a structured
    # toolUse block. `tool_calls` then stays empty, routing.should_continue()
    # ends the turn, and the raw JSON is shown to the user as if it were the
    # answer. Recover the call here so the graph routes to the tools node,
    # which is what the pre-LangGraph LlamaParser did via regex.
    if not response_dict.get("tool_calls"):
        bound_tool_names = {getattr(t, "name", None) for t in (getattr(chat_config, "langchain_tools", None) or [])}
        bound_tool_names.discard(None)
        recovered = _recover_tool_calls_from_text(response_dict.get("content"), bound_tool_names)
        if recovered:
            effective_model_id = metadata.get("inference_profile_model_id") or (
                metadata.get("fallback_model") if metadata.get("fallback_model_used") else primary_model
            )
            logger.warning(
                "Model %s emitted %d tool call(s) as plain text instead of structured toolUse "
                "block(s); recovering: %s",
                effective_model_id,
                len(recovered),
                [tc["name"] for tc in recovered],
            )
            response_dict["tool_calls"] = recovered
            # Drop the raw JSON from the visible answer -- it is the call, not
            # prose, and replaying it as assistant text would confuse the next
            # turn now that a real tool_call carries the same information.
            response_dict["content"] = ""
            metadata["recovered_text_tool_calls"] = metadata.get("recovered_text_tool_calls", 0) + len(recovered)

    if logger.isEnabledFor(logging.DEBUG):
        content_len, preview = _generate_message_preview(response_dict.get("content", ""), max_preview_len=300)
        tool_calls = response_dict.get("tool_calls") or []
        usage = response_dict.get("metadata", {}).get("usage", {})
        logger.debug(
            "LLM response — assistant (%s chars, input_tokens=%s, output_tokens=%s, tool_calls=%d): %s",
            f"{content_len:,}",
            usage.get("input_tokens"),
            usage.get("output_tokens"),
            len(tool_calls),
            preview,
        )
        for j, tc in enumerate(tool_calls):
            logger.debug("  - tool_call[%d] id=%s name=%s", j, tc.get("id"), tc.get("name"))

    # Fill in model_id from config if Bedrock didn't return it in response_metadata
    if not response_dict.get("metadata", {}).get("model_id"):
        response_dict["metadata"]["model_id"] = (
            metadata.get("fallback_model") if metadata.get("fallback_model_used") else primary_model
        )

    # Accumulate token usage into top-level metadata across tool-call rounds
    usage = response_dict.get("metadata", {}).get("usage", {})
    if usage:
        metadata["input_tokens"] = (metadata.get("input_tokens") or 0) + (usage.get("input_tokens") or 0)
        metadata["output_tokens"] = (metadata.get("output_tokens") or 0) + (usage.get("output_tokens") or 0)
        for cache_key in ("cache_read_tokens", "cache_write_tokens"):
            if cache_key in usage:
                metadata[cache_key] = (metadata.get(cache_key) or 0) + (usage.get(cache_key) or 0)
    if logger.isEnabledFor(logging.DEBUG):
        # TEMP: per-call prompt-cache summary; remove once caching is verified.
        _in = usage.get("input_tokens") or 0
        _read = usage.get("cache_read_tokens") or 0
        _write = usage.get("cache_write_tokens") or 0
        _status = "HIT" if _read else ("WRITE" if _write else "MISS")
        logger.debug(
            "[CACHE %s] model=%s total_in=%d read=%d write=%d uncached=%d out=%s (%.0f%% of input from cache)",
            _status,
            response_dict.get("metadata", {}).get("model_id"),
            _in,
            _read,
            _write,
            max(_in - _read - _write, 0),
            usage.get("output_tokens") or 0,
            (100.0 * _read / _in) if _in else 0.0,
        )
        logger.debug(
            "LLM response — cumulative token usage (input_tokens=%s, output_tokens=%s, "
            "cache_read_tokens=%s, cache_write_tokens=%s)",
            metadata.get("input_tokens", 0),
            metadata.get("output_tokens", 0),
            metadata.get("cache_read_tokens", 0),
            metadata.get("cache_write_tokens", 0),
        )

    # Update model_id with the actual model used (may differ if fallback was triggered)
    metadata["model_id"] = response_dict.get("metadata", {}).get("model_id") or primary_model

    # Surface the last call's Bedrock Converse stopReason so callers (e.g.
    # Workload Analyzer's Stage 2 report generator) can distinguish a genuine
    # empty response from a truncated one (XMGPLAT-11208), instead of always
    # seeing "unknown". Overwritten each round so it reflects the final call.
    stop_reason = response_dict.get("metadata", {}).get("stop_reason")
    metadata["stop_reason"] = stop_reason
    if stop_reason and stop_reason not in _EXPECTED_STOP_REASONS:
        logger.warning(
            "LLM call for model %s ended with unexpected stop_reason=%s (expected one of %s)",
            metadata["model_id"],
            stop_reason,
            sorted(_EXPECTED_STOP_REASONS),
        )

    # Reasoning-style models (e.g. claude-sonnet-5) can exhaust their entire
    # max_tokens budget on hidden reasoning before emitting any visible text,
    # leaving `content` empty with no indication to the end user of what
    # happened -- it looks like the assistant simply said nothing. Surface a
    # friendly placeholder instead of silently returning an empty message.
    # Scoped narrowly to max_tokens -- other stop reasons that can also leave
    # content empty (e.g. content_filtered, guardrail_intervened) are left
    # alone rather than guessing at a matching explanation for each.
    if stop_reason == "max_tokens" and not response_dict.get("content") and not response_dict.get("tool_calls"):
        logger.info(
            "Model %s produced no visible text before exhausting max_tokens; substituting a "
            "user-facing placeholder message for the empty response",
            metadata["model_id"],
        )
        response_dict["content"] = _TRUNCATED_EMPTY_RESPONSE_MESSAGE
        metadata["truncated_empty_response"] = True

    return {"messages": list(messages) + [response_dict], "metadata": metadata}
