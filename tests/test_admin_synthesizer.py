import asyncio
import json
import sys
import types
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from ._autolangchat_imports import load_module


def _load_synthesizer_module():
    embedding_pipeline_mod = load_module("autolangchat.rag.embedding_pipeline", "rag/embedding_pipeline.py")
    models_mod = load_module("autolangchat.models", "models.py")
    exceptions_mod = load_module("autolangchat.exceptions", "exceptions.py")
    feedback_base_mod = load_module("autolangchat.db.feedback_base", "db/feedback_base.py")
    kb_base_mod = load_module("autolangchat.db.kb_base", "db/kb_base.py")

    module = load_module(
        "autolangchat.admin.synthesizer",
        "admin/synthesizer.py",
        extra_modules={
            "autolangchat.rag.embedding_pipeline": embedding_pipeline_mod,
            "autolangchat.models": models_mod,
            "autolangchat.exceptions": exceptions_mod,
            "autolangchat.db.feedback_base": feedback_base_mod,
            "autolangchat.db.kb_base": kb_base_mod,
        },
    )
    return module, models_mod


synth_mod, models_mod = _load_synthesizer_module()
# Import the lazily loaded Bedrock adapter before tests stub langchain_core.messages, which it needs.
synth_mod.get_provider_registry()
FeedbackSynthesizer = synth_mod.FeedbackSynthesizer
SynthesisAction = synth_mod.SynthesisAction
SynthesisRunResult = synth_mod.SynthesisRunResult
TagGroupResult = synth_mod.TagGroupResult
_parse_article = synth_mod._parse_article
_article_to_document_content = synth_mod._article_to_document_content
_build_messages = synth_mod._build_messages

FeedbackEntry = models_mod.FeedbackEntry
Rating = models_mod.Rating
ReviewStatus = models_mod.ReviewStatus


def _registry_with_max_input(max_input_tokens):
    """``get_provider_registry`` replacement whose capabilities report ``max_input_tokens``."""
    real = synth_mod.get_provider_registry

    def factory(settings=None):
        registry = real(settings)
        registry.capabilities = lambda model: types.SimpleNamespace(max_input_tokens=max_input_tokens)
        return registry

    return factory


def _approved_entry(tags=None, correction_text="The correct answer is X.", reviewer_comment=None):
    reviewer_tags = ["perf"] if tags is None else tags
    return FeedbackEntry(
        session_id="sess-test",
        user_id="expert-1",
        query="What is the workload type?",
        ai_response="It is Y.",
        rating=Rating.NEGATIVE,
        correction_text=correction_text,
        reviewer_tags=reviewer_tags,
        reviewer_id="reviewer-1",
        reviewer_comment=reviewer_comment,
        review_status=ReviewStatus.APPROVED,
        reviewed_at=datetime.now(timezone.utc),
        model_id="anthropic.claude-test",
        created_at=datetime.now(timezone.utc),
    )


def _kb_doc(tag="perf", doc_id=None):
    return models_mod.KBDocument(
        id=doc_id or f"synthesis-{tag}-abcd1234",
        content=f"# Existing article for {tag}\n\n## Problem\nOld problem.",
        title=f"Learned correction: {tag}",
        source="feedback",
        topic=tag,
        tags=[tag],
        metadata={"tags": [tag], "synthesized": True, "source_feedback_ids": []},
    )


def _make_bedrock_client(llm_response_json):
    client = MagicMock()
    client.config = MagicMock()
    client.config.model_id = "anthropic.claude-test"
    client.generate_embeddings_batch = AsyncMock(return_value=[[0.1] * 1536])
    client._llm_response_json = llm_response_json
    return client


def _make_kb_store(existing_docs=None):
    store = MagicMock()
    store.list_documents = MagicMock(return_value=existing_docs or [])
    store.add_document = MagicMock()
    store.update_document = MagicMock(return_value=_kb_doc())
    store.add_chunk = MagicMock()
    return store


def _make_feedback_store(entries=None):
    store = MagicMock()
    store.list_entries = AsyncMock(return_value=entries or [])
    store.get = AsyncMock(return_value=entries[0] if entries else None)
    store.mark_integrated = AsyncMock()
    return store


def test_parse_article_strips_fences():
    result = _parse_article('```json\n{"action": "update"}\n```')
    assert result["action"] == "update"


def test_article_to_document_content_includes_sections():
    content = _article_to_document_content(
        {
            "title": "My Article",
            "problem": "Bad output",
            "correct_methodology": "Use X",
            "key_terms": ["alpha", "beta"],
            "examples": "Example: alpha = 1",
        }
    )
    assert "# My Article" in content
    assert "## Problem" in content
    assert "## Correct Methodology" in content
    assert "## Key Terms" in content


def test_build_messages_includes_system_and_user_roles():
    messages = _build_messages("perf", [_approved_entry()], existing_content=None)
    assert messages[0]["role"] == "system"
    assert messages[1]["role"] == "user"


@pytest.mark.asyncio
async def test_embed_and_add_chunks_calls_generate_embeddings_batch():
    synth = FeedbackSynthesizer(model_id="anthropic.claude-test")
    kb_store = _make_kb_store()
    bedrock_client = _make_bedrock_client("{}")
    long_content = " ".join(f"word{i}" for i in range(60))

    await synth._embed_and_add_chunks("doc-1", long_content, kb_store, bedrock_client)

    bedrock_client.generate_embeddings_batch.assert_awaited_once()
    kb_store.add_chunk.assert_called()


@pytest.mark.asyncio
async def test_synthesize_all_creates_new_document():
    entry = _approved_entry(tags=["perf"])
    fb_store = _make_feedback_store(entries=[entry])
    kb_store = _make_kb_store(existing_docs=[])
    bedrock_client = _make_bedrock_client(
        json.dumps(
            {
                "title": "Perf Article",
                "problem": "Wrong metric",
                "correct_methodology": "Use X",
                "key_terms": ["perf"],
                "examples": "Example",
                "source_feedback_ids": [str(entry.id)],
                "action": "create",
            }
        )
    )
    synth = FeedbackSynthesizer(model_id="anthropic.claude-test")
    llm_response_json = bedrock_client._llm_response_json

    with patch.dict(
        sys.modules,
        {
            "langchain_aws": types.SimpleNamespace(
                ChatBedrockConverse=lambda **kwargs: MagicMock(
                    ainvoke=AsyncMock(return_value=MagicMock(content=llm_response_json))
                )
            ),
            "langchain_core.messages": types.SimpleNamespace(SystemMessage=MagicMock, HumanMessage=MagicMock),
        },
    ):
        result = await synth.synthesize_all(fb_store, kb_store, bedrock_client)

    assert isinstance(result, SynthesisRunResult)
    assert result.total_integrated == 1


# ---------------------------------------------------------------------------
# synthesize_raw_content() input-size pre-check -- XMGPLAT-11402 PR review
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_synthesize_raw_content_calls_llm_when_model_has_no_known_profile():
    """model_id in these tests ("anthropic.claude-test") has no real
    max_input_tokens entry -- the pre-check must no-op (call proceeds) rather
    than block synthesis just because the model's profile is unknown."""
    synth = FeedbackSynthesizer(model_id="anthropic.claude-test")
    ainvoke = AsyncMock(return_value=MagicMock(content="a concise summary"))

    with patch.dict(
        sys.modules,
        {
            "langchain_aws": types.SimpleNamespace(ChatBedrockConverse=lambda **kwargs: MagicMock(ainvoke=ainvoke)),
            "langchain_core.messages": types.SimpleNamespace(SystemMessage=MagicMock, HumanMessage=MagicMock),
        },
    ):
        result = await synth.synthesize_raw_content(content="hello world", title="Doc")

    assert result == "a concise summary"
    ainvoke.assert_awaited_once()


@pytest.mark.asyncio
async def test_each_operation_collects_usage_in_its_own_released_ledger():
    synth = FeedbackSynthesizer(model_id="anthropic.claude-test")
    usage = {"input_tokens": 10, "output_tokens": 2}
    ainvoke = AsyncMock(return_value=MagicMock(content="summary", usage_metadata=usage))
    seen = []

    with patch.dict(
        sys.modules,
        {
            "langchain_aws": types.SimpleNamespace(ChatBedrockConverse=lambda **kwargs: MagicMock(ainvoke=ainvoke)),
            "langchain_core.messages": types.SimpleNamespace(SystemMessage=MagicMock, HumanMessage=MagicMock),
        },
    ):
        original = synth_mod._operation_ledger.get

        async def _run():
            await synth.synthesize_raw_content(content="hello", title="Doc")

        async def _run_and_capture():
            token_ledger = None
            async with synth_mod._usage_scope("probe"):
                token_ledger = original()
                await _run()
            seen.append(token_ledger)

        await asyncio.gather(_run_and_capture(), _run_and_capture())

    assert len(seen) == 2 and seen[0] is not seen[1]
    assert all(len(ledger.events) == 1 for ledger in seen)
    assert synth_mod._operation_ledger.get() is None
    assert not hasattr(synth, "usage_ledger")


@pytest.mark.asyncio
async def test_synthesize_raw_content_skips_llm_call_when_content_exceeds_model_budget():
    """A document too large for the model's context window must fail fast
    (no Bedrock round trip) rather than paying the latency of a doomed call
    that would just come back as a context-window ValidationException."""
    synth = FeedbackSynthesizer(model_id="fake.tiny-model")
    ainvoke = AsyncMock(return_value=MagicMock(content="should never be reached"))
    oversized_content = "x" * 10_000

    with (
        patch.object(synth_mod, "get_provider_registry", _registry_with_max_input(100)),
        patch.dict(
            sys.modules,
            {
                "langchain_aws": types.SimpleNamespace(ChatBedrockConverse=lambda **kwargs: MagicMock(ainvoke=ainvoke)),
                "langchain_core.messages": types.SimpleNamespace(SystemMessage=MagicMock, HumanMessage=MagicMock),
            },
        ),
        pytest.raises(ValueError, match="exceeds the estimated safe budget"),
    ):
        await synth.synthesize_raw_content(content=oversized_content, title="Huge Doc")

    ainvoke.assert_not_awaited()


@pytest.mark.asyncio
async def test_synthesize_raw_content_calls_llm_when_content_fits_model_budget():
    synth = FeedbackSynthesizer(model_id="fake.tiny-model")
    ainvoke = AsyncMock(return_value=MagicMock(content="a concise summary"))

    with (
        patch.object(synth_mod, "get_provider_registry", _registry_with_max_input(100_000)),
        patch.dict(
            sys.modules,
            {
                "langchain_aws": types.SimpleNamespace(ChatBedrockConverse=lambda **kwargs: MagicMock(ainvoke=ainvoke)),
                "langchain_core.messages": types.SimpleNamespace(SystemMessage=MagicMock, HumanMessage=MagicMock),
            },
        ),
    ):
        result = await synth.synthesize_raw_content(content="short document", title="Doc")

    assert result == "a concise summary"
    ainvoke.assert_awaited_once()


@pytest.mark.asyncio
async def test_synthesize_raw_content_fits_ordinary_page_on_small_context_model():
    """Regression for PR #160 review: comparing character counts directly
    against max_input_tokens (a *token* count) with no conversion factor
    rejected ordinary ~20k-character pages on a 16,384-token model. An
    everyday-sized page must still reach the LLM on the smallest known
    model profile."""
    synth = FeedbackSynthesizer(model_id="fake.small-model")
    ainvoke = AsyncMock(return_value=MagicMock(content="a concise summary"))
    ordinary_page_content = "x" * 20_000

    with (
        patch.object(synth_mod, "get_provider_registry", _registry_with_max_input(16_384)),
        patch.dict(
            sys.modules,
            {
                "langchain_aws": types.SimpleNamespace(ChatBedrockConverse=lambda **kwargs: MagicMock(ainvoke=ainvoke)),
                "langchain_core.messages": types.SimpleNamespace(SystemMessage=MagicMock, HumanMessage=MagicMock),
            },
        ),
    ):
        result = await synth.synthesize_raw_content(content=ordinary_page_content, title="Doc")

    assert result == "a concise summary"
    ainvoke.assert_awaited_once()
