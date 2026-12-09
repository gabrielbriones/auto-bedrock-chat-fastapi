"""Shared data models for autolangchat"""

import json
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

# ---------------------------------------------------------------------------
# Feedback models
# ---------------------------------------------------------------------------


class Rating(str, Enum):
    """User-supplied rating for an AI response.

    Binary sentiment. Whether the user proposed a fix is an orthogonal
    signal carried by the optional ``correction_text`` field on
    :class:`FeedbackEntry` (only valid when ``rating == NEGATIVE``).
    """

    POSITIVE = "positive"
    NEGATIVE = "negative"


class ReviewStatus(str, Enum):
    """Expert-review state for a feedback entry."""

    PENDING_REVIEW = "pending_review"
    APPROVED = "approved"
    REJECTED = "rejected"


# Allowed status transitions for ``FeedbackStore.update_review``.
#
# Decided entries (approved / rejected) may be updated to *either* decided
# state — including staying in the same state — so that admins can correct
# mistakes such as a wrong decision, tags, or comment.
#
# The only permanently forbidden target is ``pending_review``: once a
# decision has been recorded the entry cannot be reset to the review queue.
ALLOWED_REVIEW_TRANSITIONS: Dict[ReviewStatus, frozenset[ReviewStatus]] = {
    ReviewStatus.PENDING_REVIEW: frozenset({ReviewStatus.APPROVED, ReviewStatus.REJECTED}),
    ReviewStatus.APPROVED: frozenset({ReviewStatus.APPROVED, ReviewStatus.REJECTED}),
    ReviewStatus.REJECTED: frozenset({ReviewStatus.APPROVED, ReviewStatus.REJECTED}),
}


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class FeedbackEntry(BaseModel):
    """A single user-feedback record for an AI response.

    Mirrors the ``feedback`` table schema. Created by the WebSocket handler
    when a client submits a ``feedback`` message and persisted via
    :class:`FeedbackStore`.
    """

    model_config = ConfigDict(use_enum_values=False, validate_assignment=True)

    id: UUID = Field(default_factory=uuid4)
    session_id: str
    # Required, non-empty. Anonymous submissions (when the authorizer is
    # configured with ``allow_anonymous=True``) are stamped with the
    # ``"anonymous"`` sentinel by the WebSocket handler so audit queries
    # can distinguish "we have no identity" from a real user_id.
    user_id: str = Field(min_length=1)

    # Original AI response context
    query: str
    ai_response: str

    # User input
    rating: Rating
    score: Optional[int] = Field(default=None, ge=1, le=5)
    correction_text: Optional[str] = None
    user_comment: Optional[str] = None
    conversation_history: List[Dict[str, Any]] = []

    # Provenance
    kb_sources_used: List[Dict[str, Any]] = Field(
        default_factory=list,
        description=(
            "KB documents that were retrieved and used in the RAG response. "
            "Each entry contains: document_id (str|None), title (str|None), "
            "source (str|None), url (str|None), score (float)."
        ),
    )
    model_id: str
    provider_id: Optional[str] = Field(
        default=None, description="Provider that served the rated response; None only for rows not yet backfilled"
    )

    # Arbitrary metadata injected by the optional enrichment endpoint
    entry_metadata: Dict[str, Any] = Field(default_factory=dict)

    # Review workflow
    review_status: ReviewStatus = ReviewStatus.PENDING_REVIEW
    reviewer_id: Optional[str] = None
    reviewer_tags: List[str] = Field(default_factory=list)
    reviewer_comment: Optional[str] = None
    reviewed_at: Optional[datetime] = None

    # Set by the synthesizer when this entry is incorporated into a KB article.
    integrated_into_kb_id: Optional[str] = None
    integrated_at: Optional[datetime] = None

    # Set by the rollback endpoint when a synthesized article is removed.
    rolled_back_at: Optional[datetime] = None
    rolled_back_by: Optional[str] = None
    rollback_reason: Optional[str] = None

    created_at: datetime = Field(default_factory=_utcnow)

    @field_validator("rating", mode="before")
    @classmethod
    def _coerce_legacy_correction_rating(cls, v: Any) -> Any:
        # Backwards-compat: the ``Rating`` enum used to include a third
        # value ``"correction"`` that was retired in favor of the
        # orthogonal ``correction_text`` field. Pre-existing rows in
        # long-lived dev databases may still carry that string value.
        # Coerce on read so hydration doesn't explode; the
        # ``_migrate_legacy_correction_rows`` step in both store
        # backends rewrites the rows in place on startup.
        if isinstance(v, str) and v == "correction":
            return Rating.NEGATIVE.value
        return v

    @field_validator("correction_text", "user_comment", "reviewer_comment", "reviewer_id")
    @classmethod
    def _strip_optional_text(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        v = v.strip()
        return v or None

    @field_validator("reviewer_tags")
    @classmethod
    def _strip_reviewer_tags(cls, v: List[str]) -> List[str]:
        # Strip whitespace and drop empty tags so the persisted TEXT[] never
        # contains blanks (mirrors the spirit of the DB CHECK constraints).
        return [t.strip() for t in v if t and t.strip()]

    @field_validator("entry_metadata")
    @classmethod
    def _ensure_json_serialisable(cls, v: Dict[str, Any]) -> Dict[str, Any]:
        # entry_metadata is stored verbatim and later serialised to JSON
        # (JSONB in Postgres, json.dumps in SQLite). Reject anything that
        # isn't JSON-serialisable so we fail fast at construction time
        # instead of at the DB-write boundary.
        try:
            json.dumps(v, allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise ValueError("entry_metadata must be a JSON-serialisable dict") from exc
        return v

    @model_validator(mode="after")
    def _validate_rating_payload(self) -> "FeedbackEntry":
        # A correction is a proposed fix to the AI's answer — only
        # meaningful for negative feedback. Anything else carrying
        # ``correction_text`` indicates a malformed payload.
        if self.correction_text and self.rating != Rating.NEGATIVE:
            raise ValueError("correction_text is only allowed when rating is 'negative'")
        return self

    @model_validator(mode="after")
    def _validate_review_fields(self) -> "FeedbackEntry":
        # If a review decision has been recorded, reviewer_id and reviewed_at
        # must be present together.
        decided = self.review_status in (ReviewStatus.APPROVED, ReviewStatus.REJECTED)
        if decided and (self.reviewer_id is None or self.reviewed_at is None):
            raise ValueError(
                "reviewer_id and reviewed_at are required when review_status is " "'approved' or 'rejected'"
            )
        return self

    @model_validator(mode="after")
    def _validate_synthesis_provenance(self) -> "FeedbackEntry":
        # integrated_into_kb_id and integrated_at must be set together.
        has_id = self.integrated_into_kb_id is not None
        has_ts = self.integrated_at is not None
        if has_id != has_ts:
            raise ValueError("integrated_into_kb_id and integrated_at must both be set or both be None")
        # Integration requires an approved entry; correction_text is optional
        # (synthesis can proceed from reviewer_comment alone).
        if has_id:
            if self.review_status != ReviewStatus.APPROVED:
                raise ValueError("integrated_into_kb_id requires review_status='approved'")
        return self


class TagCount(BaseModel):
    """A single ``(tag, count)`` pair used in :class:`FeedbackStats.top_tags`."""

    model_config = ConfigDict(validate_assignment=True)

    tag: str
    count: int = Field(ge=0)


class FeedbackStats(BaseModel):
    """Aggregate counts for the feedback table.

    ``top_tags``, ``oldest_pending_hours``, and ``with_correction`` are
    extended fields populated by the admin review API.
    They default to safe empty values so existing callers that
    only inspect ``total`` / ``by_status`` / ``by_rating`` continue to
    work.

    ``with_correction`` is the count of entries that include a
    user-proposed fix (``correction_text`` non-NULL). It's an orthogonal
    signal to ``by_rating`` — by construction those entries are also
    counted under ``by_rating[NEGATIVE]``.
    """

    model_config = ConfigDict(validate_assignment=True)

    total: int = 0
    by_status: Dict[ReviewStatus, int] = Field(default_factory=dict)
    by_rating: Dict[Rating, int] = Field(default_factory=dict)
    with_correction: int = 0
    top_tags: List[TagCount] = Field(default_factory=list)
    oldest_pending_hours: Optional[float] = None
    integrated_count: int = 0


class FeedbackListFilters(BaseModel):
    """Optional filter set for :meth:`BaseFeedbackStore.list_entries`.

    Every field is optional; ``None`` means "no constraint". ``tags`` uses
    overlap semantics (matches entries that have *any* of the listed tags
    in ``reviewer_tags``). ``date_from`` is inclusive, ``date_to`` is
    exclusive — mirroring :meth:`BaseFeedbackStore.list_by_date_range`.
    """

    model_config = ConfigDict(validate_assignment=True)

    status: Optional[ReviewStatus] = None
    rating: Optional[Rating] = None
    has_correction: Optional[bool] = None
    has_integrated: Optional[bool] = None
    tags: Optional[List[str]] = None
    date_from: Optional[datetime] = None
    date_to: Optional[datetime] = None
    user_id: Optional[str] = None

    @field_validator("tags")
    @classmethod
    def _strip_tags(cls, v: Optional[List[str]]) -> Optional[List[str]]:
        if v is None:
            return None
        normalized = [t.strip() for t in v if t and t.strip()]
        # Treat an all-blank list the same as "no constraint" — callers
        # passing ``tags=["", "  "]`` clearly didn't intend a filter that
        # can never match.
        return normalized or None

    @field_validator("user_id")
    @classmethod
    def _strip_user_id(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        v = v.strip()
        return v or None

    @model_validator(mode="after")
    def _validate_date_window(self) -> "FeedbackListFilters":
        if self.date_from is not None and self.date_to is not None and self.date_to <= self.date_from:
            raise ValueError("date_to must be after date_from")
        return self


class FeedbackListResponse(BaseModel):
    """Paginated envelope returned by the admin feedback list endpoint."""

    model_config = ConfigDict(validate_assignment=True)

    items: List[FeedbackEntry]
    total: int = Field(ge=0)
    limit: int = Field(ge=1)
    offset: int = Field(ge=0)


class ReviewUpdateRequest(BaseModel):
    """Request body for ``PATCH /admin/feedback/{id}``.

    Only the decision fields a reviewer can directly set are accepted.
    ``reviewer_id`` and ``reviewed_at`` are derived server-side from the
    authenticated admin identity and the current time, so any attempt to
    set them in the body is rejected via ``model_config = extra='forbid'``
    (returns 422 from FastAPI's validator).
    """

    model_config = ConfigDict(extra="forbid", validate_assignment=True)

    review_status: ReviewStatus
    reviewer_tags: List[str] = Field(default_factory=list)
    reviewer_comment: Optional[str] = None

    @field_validator("review_status")
    @classmethod
    def _reject_pending(cls, v: ReviewStatus) -> ReviewStatus:
        # The reviewer can move an entry to ``approved`` or ``rejected``;
        # transitioning back into ``pending_review`` is not a valid
        # outcome of a review action (and the store would reject it too,
        # but failing fast here gives a 422 from Pydantic instead of a
        # 409 from the DB layer).
        if v == ReviewStatus.PENDING_REVIEW:
            raise ValueError("review_status must be 'approved' or 'rejected'")
        return v

    @field_validator("reviewer_tags")
    @classmethod
    def _strip_reviewer_tags(cls, v: List[str]) -> List[str]:
        return [t.strip() for t in v if t and t.strip()]

    @field_validator("reviewer_comment")
    @classmethod
    def _strip_reviewer_comment(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        v = v.strip()
        return v or None


# ---------------------------------------------------------------------------
# Knowledge-base admin models
# ---------------------------------------------------------------------------


class KBDocument(BaseModel):
    """A knowledge-base document as exposed by the admin API.

    Mirrors the ``documents`` table shape used by both the SQLite and
    pgvector KB backends. ``tags`` is a convenience projection of
    ``metadata['tags']`` — the storage layer keeps tags inside the
    JSON ``metadata`` column so no schema migration is required. The
    store guarantees that this field and ``metadata['tags']`` stay in
    sync on read and on write.

    ``chunk_count`` is populated by :meth:`BaseKBStore.list_documents`
    and :meth:`BaseKBStore.update_document` via a JOIN; ``None`` means
    "not populated" (callers that don't need the count avoid the JOIN
    cost).
    """

    model_config = ConfigDict(validate_assignment=True)

    id: str = Field(min_length=1)
    content: str
    title: Optional[str] = None
    source: Optional[str] = None
    source_url: Optional[str] = None
    topic: Optional[str] = None
    date_published: Optional[str] = None
    metadata: Dict[str, Any] = Field(default_factory=dict)
    tags: List[str] = Field(default_factory=list)
    chunk_count: Optional[int] = None
    created_at: Optional[datetime] = None
    credibility_score: float = 1.0
    removal_flagged: bool = False

    @field_validator("tags")
    @classmethod
    def _normalize_tags(cls, v: List[str]) -> List[str]:
        # Match feedback-tag hygiene: strip + drop blanks + dedupe (case-sensitive,
        # preserving first-seen order so callers see what they wrote).
        seen: set[str] = set()
        out: List[str] = []
        for t in v or []:
            if not t:
                continue
            t = t.strip()
            if not t or t in seen:
                continue
            seen.add(t)
            out.append(t)
        return out


class KBDocumentListFilters(BaseModel):
    """Optional filter set for :meth:`BaseKBStore.list_documents`.

    All fields optional; ``None`` means "no constraint". ``tags`` uses
    overlap semantics (matches documents whose ``metadata['tags']``
    contains *any* of the listed tags). ``date_from`` / ``date_to``
    filter on the ``date_published`` column; ``date_from`` inclusive,
    ``date_to`` exclusive — mirroring :class:`FeedbackListFilters`.
    """

    model_config = ConfigDict(validate_assignment=True)

    source: Optional[str] = None
    topic: Optional[str] = None
    tags: Optional[List[str]] = None
    date_from: Optional[datetime] = None
    date_to: Optional[datetime] = None
    removal_flagged: Optional[bool] = None

    @field_validator("source", "topic")
    @classmethod
    def _strip_str(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        v = v.strip()
        return v or None

    @field_validator("tags")
    @classmethod
    def _strip_tags(cls, v: Optional[List[str]]) -> Optional[List[str]]:
        if v is None:
            return None
        normalized = [t.strip() for t in v if t and t.strip()]
        return normalized or None

    @model_validator(mode="after")
    def _validate_date_window(self) -> "KBDocumentListFilters":
        if self.date_from is not None and self.date_to is not None and self.date_to <= self.date_from:
            raise ValueError("date_to must be after date_from")
        return self


class KBDocumentListResponse(BaseModel):
    """Paginated envelope returned by the admin KB list endpoint."""

    model_config = ConfigDict(validate_assignment=True)

    items: List[KBDocument]
    total: int = Field(ge=0)
    limit: int = Field(ge=1)
    offset: int = Field(ge=0)


# ---------------------------------------------------------------------------
# Admin API error envelope
# ---------------------------------------------------------------------------


class ErrorResponse(BaseModel):
    """Standardized error envelope for every admin endpoint.

    Surfaced in OpenAPI as the response schema for 400 / 404 / 409 /
    401 / 403. ``code`` is a stable machine-readable identifier
    (snake_case, never localized) and ``detail`` is a human-readable
    message. ``errors`` is populated only on validation failures and
    mirrors the structure FastAPI emits for 422, so client libraries
    can render field-level diagnostics uniformly.
    """

    model_config = ConfigDict(validate_assignment=True)

    code: str = Field(description="Stable machine-readable error code (snake_case)")
    detail: str = Field(description="Human-readable error message")
    errors: Optional[List[Dict[str, Any]]] = Field(
        default=None,
        description="Field-level diagnostics (validation failures only)",
    )


# ---------------------------------------------------------------------------
# Token usage analytics models
# ---------------------------------------------------------------------------


_AGGREGATE_CURRENCY_DESCRIPTION = (
    "Currency of the summed cost; null when no turn is priced or priced turns use more than one currency"
)
_PROVIDER_ID_DESCRIPTION = "Stored provider id; may name a provider that is no longer configured"
_PROVIDER_LABEL_DESCRIPTION = "Configured provider label; the raw provider id when the provider is no longer configured"


class TokenSummaryItem(BaseModel):
    """Aggregate token usage for a single model, across all recorded turns.

    Populated from :meth:`BaseTokenUsageStore.aggregate_by_model`.
    """

    model_config = ConfigDict(validate_assignment=True)

    provider_id: Optional[str] = Field(default=None, description=_PROVIDER_ID_DESCRIPTION)
    provider_label: Optional[str] = Field(default=None, description=_PROVIDER_LABEL_DESCRIPTION)
    model_id: str
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)
    cache_read_tokens: int = Field(
        default=0, ge=0, description="Prompt tokens served from the prompt cache (subset of input_tokens)"
    )
    cache_write_tokens: int = Field(
        default=0, ge=0, description="Prompt tokens written to the prompt cache (subset of input_tokens)"
    )
    turn_count: int = Field(ge=0)
    estimated_cost_micros: Optional[int] = Field(
        default=None, ge=0, description="Summed estimated cost of priced turns, in micros of their currency"
    )
    unpriced_turn_count: int = Field(default=0, ge=0, description="Turns with an unknown cost estimate")
    currency: Optional[str] = Field(default=None, description=_AGGREGATE_CURRENCY_DESCRIPTION)


class TokenSummaryResponse(BaseModel):
    """Envelope returned by ``GET /admin/tokens/summary``."""

    model_config = ConfigDict(validate_assignment=True)

    items: List[TokenSummaryItem]


class TokenByProviderItem(BaseModel):
    """Aggregate token usage for a single provider, across all recorded turns.

    Populated from :meth:`BaseTokenUsageStore.aggregate_by_provider`.
    """

    model_config = ConfigDict(validate_assignment=True)

    provider_id: Optional[str] = Field(default=None, description=_PROVIDER_ID_DESCRIPTION)
    provider_label: Optional[str] = Field(default=None, description=_PROVIDER_LABEL_DESCRIPTION)
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)
    cache_read_tokens: int = Field(
        default=0, ge=0, description="Prompt tokens served from the prompt cache (subset of input_tokens)"
    )
    cache_write_tokens: int = Field(
        default=0, ge=0, description="Prompt tokens written to the prompt cache (subset of input_tokens)"
    )
    turn_count: int = Field(ge=0)
    estimated_cost_micros: Optional[int] = Field(
        default=None, ge=0, description="Summed estimated cost of priced turns, in micros of their currency"
    )
    unpriced_turn_count: int = Field(default=0, ge=0, description="Turns with an unknown cost estimate")
    currency: Optional[str] = Field(default=None, description=_AGGREGATE_CURRENCY_DESCRIPTION)


class TokenByProviderResponse(BaseModel):
    """Envelope returned by ``GET /admin/tokens/by-provider``."""

    model_config = ConfigDict(validate_assignment=True)

    items: List[TokenByProviderItem]


class TokenByUserItem(BaseModel):
    """A single per-turn token-usage row for one user.

    Populated from :meth:`BaseTokenUsageStore.list_by_user`.
    """

    model_config = ConfigDict(validate_assignment=True)

    session_id: str
    provider_id: Optional[str] = Field(default=None, description=_PROVIDER_ID_DESCRIPTION)
    provider_label: Optional[str] = Field(default=None, description=_PROVIDER_LABEL_DESCRIPTION)
    model_id: str
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)
    cache_read_tokens: int = Field(
        default=0, ge=0, description="Prompt tokens served from the prompt cache (subset of input_tokens)"
    )
    cache_write_tokens: int = Field(
        default=0, ge=0, description="Prompt tokens written to the prompt cache (subset of input_tokens)"
    )
    turn_ts: str
    turn_id: Optional[str] = None
    estimated_cost_micros: Optional[int] = Field(
        default=None, ge=0, description="Estimated cost in micros of `currency`; null when any model is unpriced"
    )
    currency: Optional[str] = None
    pricing_revision: Optional[str] = None
    final: bool = Field(default=True, description="False while post-response calls (e.g. title) are pending")


class TokenByUserResponse(BaseModel):
    """Envelope returned by ``GET /admin/tokens/by-user``."""

    model_config = ConfigDict(validate_assignment=True)

    user_id: str
    items: List[TokenByUserItem]


class TokenByDayItem(BaseModel):
    """Aggregate token usage for a single UTC calendar day.

    Populated from :meth:`BaseTokenUsageStore.aggregate_by_day`.
    """

    model_config = ConfigDict(validate_assignment=True)

    date: str
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)
    cache_read_tokens: int = Field(
        default=0, ge=0, description="Prompt tokens served from the prompt cache (subset of input_tokens)"
    )
    cache_write_tokens: int = Field(
        default=0, ge=0, description="Prompt tokens written to the prompt cache (subset of input_tokens)"
    )
    turn_count: int = Field(ge=0)
    estimated_cost_micros: Optional[int] = Field(
        default=None, ge=0, description="Summed estimated cost of priced turns, in micros of their currency"
    )
    unpriced_turn_count: int = Field(default=0, ge=0, description="Turns with an unknown cost estimate")
    currency: Optional[str] = Field(default=None, description=_AGGREGATE_CURRENCY_DESCRIPTION)


class TokenByDayResponse(BaseModel):
    """Envelope returned by ``GET /admin/tokens/by-day``."""

    model_config = ConfigDict(validate_assignment=True)

    items: List[TokenByDayItem]


class TokenTopUserItem(BaseModel):
    """Aggregate token usage for a single user, used by the top-users ranking."""

    model_config = ConfigDict(validate_assignment=True)

    user_id: str
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)
    cache_read_tokens: int = Field(
        default=0, ge=0, description="Prompt tokens served from the prompt cache (subset of input_tokens)"
    )
    cache_write_tokens: int = Field(
        default=0, ge=0, description="Prompt tokens written to the prompt cache (subset of input_tokens)"
    )
    estimated_cost_micros: Optional[int] = Field(
        default=None, ge=0, description="Summed estimated cost of priced turns, in micros of their currency"
    )
    unpriced_turn_count: int = Field(default=0, ge=0, description="Turns with an unknown cost estimate")
    currency: Optional[str] = Field(default=None, description=_AGGREGATE_CURRENCY_DESCRIPTION)


class TokenTopUsersResponse(BaseModel):
    """Envelope returned by ``GET /admin/tokens/top-users``."""

    model_config = ConfigDict(validate_assignment=True)

    items: List[TokenTopUserItem]


# ---------------------------------------------------------------------------
# Conversation REST API models
# ---------------------------------------------------------------------------


class ConversationResponse(BaseModel):
    """A single conversation metadata row.

    Mirrors the ``dict`` shape returned by
    :meth:`~autolangchat.db.conversation_base.BaseConversationStore.get_conversation`.
    ``id`` equals the LangGraph checkpoint ``thread_id`` for this
    conversation — message history itself is not part of this model; see
    :class:`ConversationMessagesResponse`.
    """

    model_config = ConfigDict(validate_assignment=True)

    id: str
    user_id: str
    title: Optional[str] = None
    created_at: str
    updated_at: str
    message_count: int = Field(ge=0)
    metadata: Dict[str, Any] = Field(default_factory=dict)
    is_archived: bool = False


class ConversationListResponse(BaseModel):
    """Paginated envelope returned by ``GET /chat/conversations``."""

    model_config = ConfigDict(validate_assignment=True)

    items: List[ConversationResponse]
    total: int = Field(ge=0)
    limit: int = Field(ge=1)
    offset: int = Field(ge=0)


class ConversationCreateRequest(BaseModel):
    """Request body for ``POST /chat/conversations``.

    ``user_id`` must match the authenticated caller's resolved identity —
    it is not a way to create a conversation on another user's behalf.
    """

    model_config = ConfigDict(extra="forbid", validate_assignment=True)

    user_id: str
    title: Optional[str] = None

    @field_validator("user_id")
    @classmethod
    def _strip_user_id(cls, v: str) -> str:
        v = (v or "").strip()
        if not v:
            raise ValueError("user_id must not be blank")
        return v


class ConversationUpdateRequest(BaseModel):
    """Request body for ``PATCH /chat/conversations/{conversation_id}``.

    At least one of ``title``/``metadata`` must be provided (mirrors
    :meth:`BaseConversationStore.update_conversation`).
    """

    model_config = ConfigDict(extra="forbid", validate_assignment=True)

    title: Optional[str] = None
    metadata: Optional[Dict[str, Any]] = None

    @field_validator("title")
    @classmethod
    def _strip_title(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        v = v.strip()
        if not v or v == "":
            raise ValueError("Title must not be blank")
        return v

    @model_validator(mode="after")
    def _require_at_least_one_field(self) -> "ConversationUpdateRequest":
        if self.title is None and self.metadata is None:
            raise ValueError("At least one of title or metadata must be provided")
        return self


class ConversationDeleteAllResponse(BaseModel):
    """Response body for ``DELETE /chat/conversations?user_id=``."""

    model_config = ConfigDict(validate_assignment=True)

    deleted_count: int = Field(ge=0)


class ConversationMessageItem(BaseModel):
    """A single message within a conversation's LangGraph checkpoint history.

    Same shape as the WebSocket ``history``/``conversation_loaded`` message
    items.
    """

    model_config = ConfigDict(validate_assignment=True)

    message_id: Optional[str] = None
    role: Optional[str] = None
    content: str = ""
    timestamp: Optional[str] = None
    tool_calls: List[Dict[str, Any]] = Field(default_factory=list)
    tool_results: List[Dict[str, Any]] = Field(default_factory=list)
    metadata: Dict[str, Any] = Field(default_factory=dict)


class ConversationMessagesResponse(BaseModel):
    """Response body for ``GET /chat/conversations/{conversation_id}/messages``."""

    model_config = ConfigDict(validate_assignment=True)

    conversation_id: str
    messages: List[ConversationMessageItem]
    in_progress: bool = False
