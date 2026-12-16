"""
Token usage storage — abstract interface.

Concrete backends live in:

* :mod:`autolangchat.db.token_usage_sqlite` (zero-config default)
* :mod:`autolangchat.db.token_usage_postgres` (production)

Use :func:`autolangchat.db.create_token_usage_store` to build the
backend selected by ``ChatConfig.token_usage_storage_type``.

Token semantics
---------------
``input_tokens`` is the *total* prompt-token count for a turn, **including**
any prompt-cache tokens. ``cache_read_tokens`` (prompt tokens served from
the provider's prompt cache) and ``cache_write_tokens`` (prompt tokens
written to the prompt cache) are *subsets* of ``input_tokens``, so the
uncached input is ``input_tokens - cache_read_tokens - cache_write_tokens``.
Rankings/totals based on ``input_tokens + output_tokens`` therefore already
account for cached tokens.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Sequence

if TYPE_CHECKING:
    from ..usage.ledger import UsageEvent


class BaseTokenUsageStore(ABC):
    """Abstract async data-access layer for per-turn token-usage records.

    Concrete backends (SQLite, Postgres) implement the same surface so the
    rest of the codebase — notably the WebSocket handler — doesn't depend
    on the storage technology.
    """

    @abstractmethod
    async def open(self) -> None:
        """Acquire any underlying resources and (optionally) bootstrap schema."""

    @abstractmethod
    async def close(self) -> None:
        """Release underlying resources."""

    @abstractmethod
    async def record_turn(
        self,
        turn_id: str,
        session_id: str,
        user_id: Optional[str],
        model_id: str,
        input_tokens: int,
        output_tokens: int,
        turn_ts: datetime,
        cache_read_tokens: int = 0,
        cache_write_tokens: int = 0,
        estimated_cost_micros: Optional[int] = None,
        currency: Optional[str] = None,
        pricing_revision: Optional[str] = None,
        final: bool = True,
        provider_id: Optional[str] = None,
    ) -> None:
        """Insert or update one turn's token counts.

        ``provider_id`` is the provider that served the turn's chat model (the
        default provider when omitted).

        ``input_tokens`` is the total prompt-token count, including cache
        tokens; ``cache_read_tokens`` / ``cache_write_tokens`` are subsets of
        it (see the module docstring) and default to ``0`` for providers or
        turns without prompt-cache information. ``estimated_cost_micros`` is
        ``None`` when any of the turn's models is unpriced.

        Upsert keyed by ``turn_id``: only a pending (``final=False``) row is
        updated; once a row is final, later writes for the same ``turn_id``
        are ignored, so replays and retries are idempotent.
        """

    async def record_events(self, events: Sequence["UsageEvent"]) -> None:
        """Persist per-invocation usage events, ignoring event ids already stored.

        Backends without an events table may leave this as a no-op.
        """

    @abstractmethod
    async def list_by_user(
        self,
        user_id: str,
        limit: int = 50,
        offset: int = 0,
        provider_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Return per-turn token-usage rows for ``user_id``, newest first.

        ``provider_id`` restricts the rows to turns served by that provider. Every
        row also carries its ``provider_id``.

        Each row is a ``dict`` with keys ``session_id``, ``model_id``,
        ``input_tokens``, ``output_tokens``, ``cache_read_tokens``,
        ``cache_write_tokens``, ``turn_ts`` (an ISO-8601 string). The two
        cache counters are subsets of ``input_tokens``. Rows also carry
        ``turn_id``, ``estimated_cost_micros``, ``currency``,
        ``pricing_revision`` and ``final``. Pagination follows the same contract as
        :meth:`~autolangchat.db.feedback_base.BaseFeedbackStore.list_pending`:
        ``limit`` must be positive, ``offset`` non-negative.
        """

    @abstractmethod
    async def aggregate_by_model(self, provider_id: Optional[str] = None) -> List[Dict[str, Any]]:
        """Return per-model aggregate token usage across all recorded turns.

        Rows are grouped by ``(provider_id, model_id)`` -- the same model id can be
        served by two providers -- and optionally restricted to one ``provider_id``.

        Each row is a ``dict`` with keys ``model_id``, ``input_tokens``
        (summed), ``output_tokens`` (summed), ``cache_read_tokens`` (summed),
        ``cache_write_tokens`` (summed), ``turn_count``. The cache counters
        are subsets of ``input_tokens``. Like every aggregate, rows also carry
        ``estimated_cost_micros`` (summed over priced turns, ``None`` when
        none are priced or the priced turns use more than one currency),
        ``currency`` (that shared currency, else ``None``) and
        ``unpriced_turn_count``.
        """

    @abstractmethod
    async def aggregate_by_provider(self) -> List[Dict[str, Any]]:
        """Return aggregate token usage per provider across all recorded turns.

        Each row is a ``dict`` with keys ``provider_id`` (the stored id, which
        may name a provider that is no longer configured), ``input_tokens``,
        ``output_tokens``, ``cache_read_tokens``, ``cache_write_tokens``
        (all summed), ``turn_count`` and the cost fields of the other aggregates.
        """

    @abstractmethod
    async def aggregate_by_day(
        self,
        start: datetime,
        end: datetime,
        provider_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Return per-day aggregate token usage within ``[start, end)``.

        ``provider_id`` restricts the turns counted to that provider.

        Day buckets are computed in UTC. This is enforced at query time by
        each backend's ``aggregate_by_day`` implementation (independent of
        DB session timezone settings) — ``record_turn`` does not itself
        guarantee ``turn_ts`` is UTC-normalized on write; callers are
        expected to pass a UTC-aware ``datetime``. Each row is a ``dict``
        with keys ``date`` (an ``"YYYY-MM-DD"`` string), ``input_tokens``
        (summed), ``output_tokens`` (summed), ``cache_read_tokens`` (summed),
        ``cache_write_tokens`` (summed), ``turn_count``. The cache counters
        are subsets of ``input_tokens``. ``end`` must be strictly after
        ``start``.
        """

    @abstractmethod
    async def aggregate_by_user(self, limit: int = 10, provider_id: Optional[str] = None) -> List[Dict[str, Any]]:
        """Return the top ``limit`` users ranked by combined token usage.

        ``provider_id`` restricts the turns counted to that provider.

        Ranking key is ``input_tokens + output_tokens`` (summed across all
        turns), descending — ``input_tokens`` already includes cache tokens,
        so they are not added again. Rows with a ``NULL``/``None`` ``user_id``
        (anonymous sessions) are excluded — there's no meaningful "user" to
        rank. Each row is a ``dict`` with keys ``user_id``, ``input_tokens``
        (summed), ``output_tokens`` (summed), ``cache_read_tokens`` (summed),
        ``cache_write_tokens`` (summed). ``limit`` must be positive.
        """
