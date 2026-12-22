"""Custom exceptions for autolangchat"""


class AutoLangChatError(Exception):
    """Base exception for all autolangchat errors"""

    pass


class ConfigurationError(AutoLangChatError):
    """Raised when there's an issue with configuration"""

    pass


class SessionError(AutoLangChatError):
    """Raised when there's an issue with session management"""

    pass


class LLMClientError(AutoLangChatError):
    """Raised when there's an issue with LLM API calls.

    This is the generic, service-agnostic base for all LLM transport
    errors.  Subclass it for provider-specific errors (e.g.
    ``BedrockClientError``).
    """

    pass


class ProviderCallError(LLMClientError):
    """A failed backend call, with credentials removed and no exception chain.

    Raised by adapters whose backend errors may echo secrets. ``code`` and ``status_code`` keep what the graph
    keys on (for example ``context_length_exceeded``) without the raw exception.
    """

    def __init__(self, message: str, *, code: "str | None" = None, status_code: "int | None" = None):
        super().__init__(message)
        self.code = code
        self.status_code = status_code


class BedrockClientError(LLMClientError):
    """Raised when there's an issue with Bedrock API calls.

    Bedrock-specific subclass of ``LLMClientError``.  Raised by
    :mod:`autolangchat.rag.bedrock_embeddings` for embedding failures.
    """

    pass


class ContextWindowExceededError(LLMClientError):
    """Raised when the input exceeds the model's context window.

    This is a recoverable error — the LangGraph preprocessing node can
    attempt to reduce message history or summarize content before retrying.
    """

    pass


class EmbeddingError(LLMClientError):
    """An embeddings request failed; the message is safe to log (no credentials).

    ``retryable`` is ``False`` when the provider rejected the request for good (bad key, invalid input).
    """

    def __init__(self, message: str, *, retryable: bool = True):
        super().__init__(message)
        self.retryable = retryable


class EmbeddingDimensionError(EmbeddingError):
    """A model returned vectors whose width differs from its embedding profile's ``dimensions``."""

    def __init__(self, message: str):
        super().__init__(message, retryable=False)


class EmbeddingAuthenticationError(EmbeddingError):
    """The provider rejected the credentials or access to the model: every request fails until that is fixed."""

    def __init__(self, message: str):
        super().__init__(message, retryable=False)


class ModelError(AutoLangChatError):
    """Raised when there's an issue with AI model operations"""

    pass


class ModelInvocationError(ModelError):
    """Raised when Bedrock rejects a request for a specific model (e.g. an
    unsupported parameter combination, a model that requires a cross-region
    inference profile ID instead of the bare model ID, an output-token cap
    violation, ...).

    Carries the ``model_id`` and the raw ``reason`` (the underlying
    exception's message) separately from the human-readable ``str(self)``,
    so callers -- e.g. the WebSocket error handler -- can build a
    user-facing message without re-parsing text.
    """

    def __init__(self, message: str, *, model_id: str, reason: str):
        super().__init__(message)
        self.model_id = model_id
        self.reason = reason


class ToolError(AutoLangChatError):
    """Raised when there's an issue with tool operations"""

    pass


class ToolHTTPError(ToolError):
    """Raised by ToolManager._execute_single_tool_call() for an HTTP >=400 response.

    Carries status_code/details as attributes so callers (execute_tool_calls()'s
    result-shape handling, reactive auth-expiration detection) can identify an
    HTTP failure by exception type alone -- never by sniffing dict keys, which
    would risk misclassifying an arbitrary successful JSON payload that happens
    to reuse the same key names (e.g. {"status_code": 200, "data": ...}).
    """

    def __init__(self, status_code: int, details: str):
        self.status_code = status_code
        self.details = details
        super().__init__(f"HTTP {status_code}")


class AuthenticationError(AutoLangChatError):
    """Raised when there's an authentication issue"""

    pass


class RateLimitError(AutoLangChatError):
    """Raised when rate limits are exceeded"""

    pass


class ToolsGenerationError(AutoLangChatError):
    """Raised when there's an issue generating tools from FastAPI routes"""

    pass


class WebSocketError(AutoLangChatError):
    """Raised when there's an issue with WebSocket communication"""

    pass


# ---------------------------------------------------------------------------
# Feedback
# ---------------------------------------------------------------------------


class FeedbackError(AutoLangChatError):
    """Base exception for feedback-store operations."""

    pass


class FeedbackNotFoundError(FeedbackError):
    """Raised when a feedback entry cannot be located by id."""

    pass


class InvalidStatusTransitionError(FeedbackError):
    """Raised when an attempted ``review_status`` change is not allowed."""

    pass


class AlreadyIntegratedError(FeedbackError):
    """Raised when synthesis is attempted on an entry already linked to a KB document."""

    pass


class UnauthorizedFeedbackError(FeedbackError):
    """Raised when a user is not permitted to submit or modify feedback."""

    pass


# ---------------------------------------------------------------------------
# Knowledge-base store
# ---------------------------------------------------------------------------


class KBStoreError(AutoLangChatError):
    """Base exception for knowledge-base store admin operations."""

    pass


class KBDocumentNotFoundError(KBStoreError):
    """Raised when a KB document cannot be located by id."""

    pass


class EmbeddingSetError(KBStoreError):
    """Base exception for knowledge-base embedding-set operations."""

    pass


class EmbeddingSetNotFoundError(EmbeddingSetError):
    """Raised when an embedding set cannot be located."""

    pass


class EmbeddingSetExistsError(EmbeddingSetError):
    """Raised when creating an embedding set for a (provider, model) pair that already has one."""

    pass


class InvalidEmbeddingSetTransitionError(EmbeddingSetError):
    """Raised when an embedding set's status change is not part of its lifecycle."""

    pass


class EmbeddingSetBusyError(EmbeddingSetError):
    """Raised when an embedding-set change needs the build lock that a running build holds."""

    pass


class EmbeddingSetInUseError(EmbeddingSetError):
    """Raised when dropping an embedding set that is configured or searchable, without forcing it."""

    pass


# ---------------------------------------------------------------------------
# Conversation store
# ---------------------------------------------------------------------------


class ConversationError(AutoLangChatError):
    """Base exception for conversation-store operations."""

    pass


class ConversationNotFoundError(ConversationError):
    """Raised when a conversation cannot be located by id."""

    pass


# ---------------------------------------------------------------------------
# Skill store
# ---------------------------------------------------------------------------


class SkillError(AutoLangChatError):
    """Base exception for skill-store operations."""

    pass


class SkillNotFoundError(SkillError):
    """Raised when a skill cannot be located by name."""

    pass


class SkillAlreadyExistsError(SkillError):
    """Raised when creating a skill whose name is already taken."""

    pass


class SkillRevisionConflictError(SkillError):
    """Raised when a write's ``expected_revision`` no longer matches the stored skill.

    ``current`` is the stored :class:`~autolangchat.skills.models.Skill`, left unchanged.
    """

    def __init__(self, message: str, *, current: object):
        super().__init__(message)
        self.current = current


# ---------------------------------------------------------------------------
# Admin API
# ---------------------------------------------------------------------------


class AdminAPIError(AutoLangChatError):
    """Application-layer error raised by admin HTTP routes.

    A central exception handler (registered by
    :meth:`AutoLangChatPlugin._setup_admin_routes`) maps this — and the
    domain-specific :class:`FeedbackNotFoundError` /
    :class:`InvalidStatusTransitionError` / :class:`KBDocumentNotFoundError`
    — to a standardized response envelope ``{detail, code}`` so every
    admin endpoint emits consistent error JSON.

    Attributes
    ----------
    status_code:
        HTTP status code to emit.
    code:
        Stable machine-readable error code (e.g. ``"invalid_filters"``).
        Surfaced as the ``code`` field of the error envelope and meant
        to be programmatically matched by clients — never localize.
    detail:
        Human-readable message, optionally with structured ``errors``
        appended (only carried on validation failures). Surfaced as
        ``detail`` of the envelope.
    """

    def __init__(self, *, status_code: int, code: str, detail: str, errors: object = None):
        super().__init__(detail)
        self.status_code = status_code
        self.code = code
        self.detail = detail
        self.errors = errors
