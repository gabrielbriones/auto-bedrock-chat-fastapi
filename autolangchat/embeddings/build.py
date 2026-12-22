"""Building an embedding set: embed every chunk it does not hold yet, resumably.

Progress lives in the store (each chunk's status), so a build stopped by a restart continues where it was. Each
batch is one request, throttled by the model's ``max_batches_per_minute`` and retried with exponential backoff; a
batch that still fails is retried chunk by chunk so one bad chunk does not fail its neighbours. Failed chunks get
``max_attempts`` passes per build. A run of failed batches (the provider is down) stops the build early; the next
build resumes it. A configuration error (wrong vector width, unusable model) or rejected credentials stop it at once
and fail the set. Results for a chunk deleted or edited while it was being embedded are discarded.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import defaultdict
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, TypeVar

from ..db.embedding_set_base import BaseEmbeddingSetStore
from ..exceptions import (
    ConfigurationError,
    EmbeddingAuthenticationError,
    EmbeddingDimensionError,
    EmbeddingError,
    EmbeddingSetError,
)
from ..providers.base import ModelRef
from .client import EmbeddingClient
from .sets import ChunkText, EmbeddingSet, EmbeddingSetStatus

logger = logging.getLogger(__name__)

T = TypeVar("T")
Clock = Callable[[], float]
Sleep = Callable[[float], Awaitable[Any]]


async def run_in_thread(function: Callable[..., T], *args: Any) -> T:
    """``function(*args)`` off the event loop; a cancellation waits for it to finish before propagating.

    A thread cannot be stopped, so without the wait a cancelled caller would release its locks or close the store
    while the call still uses them.
    """
    task = asyncio.ensure_future(asyncio.to_thread(function, *args))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await asyncio.wait({task})
        raise


# Errors no retry can fix: the configuration or the credentials are wrong.
PERMANENT_ERRORS: tuple[type[Exception], ...] = (
    EmbeddingDimensionError,
    EmbeddingAuthenticationError,
    ConfigurationError,
)


@dataclass(frozen=True)
class RetryPolicy:
    """``attempts`` tries of a call, waiting ``base_delay * 2**n`` (capped at ``max_delay``) seconds in between."""

    attempts: int = 3
    base_delay: float = 1.0
    max_delay: float = 30.0

    def delay(self, attempt: int) -> float:
        """Seconds to wait after failed attempt number ``attempt`` (1-based)."""
        return min(self.max_delay, self.base_delay * 2 ** (attempt - 1))

    async def run(self, call: Callable[[], Awaitable[T]], sleep: Sleep = asyncio.sleep) -> T:
        for attempt in range(1, self.attempts + 1):
            try:
                return await call()
            except EmbeddingError as exc:
                if attempt == self.attempts or not exc.retryable:
                    raise
                logger.debug("Embedding request failed (attempt %d/%d): %s", attempt, self.attempts, exc)
                await sleep(self.delay(attempt))
        raise AssertionError("unreachable")  # pragma: no cover


class RateLimiter:
    """At most ``per_minute`` acquisitions a minute, evenly spaced; no limit when ``per_minute`` is ``None``."""

    def __init__(self, per_minute: int | None, clock: Clock = time.monotonic, sleep: Sleep = asyncio.sleep):
        self._interval = 60.0 / per_minute if per_minute else 0.0
        self._clock = clock
        self._sleep = sleep
        self._next_slot = 0.0

    async def acquire(self) -> None:
        if not self._interval:
            return
        now = self._clock()
        if self._next_slot > now:
            await self._sleep(self._next_slot - now)
            now = self._next_slot
        self._next_slot = now + self._interval


class BuildProgress:
    """Live progress of one build, logged every ``interval`` seconds (processed/total, failures, ETA)."""

    def __init__(self, ref: ModelRef, total: int, interval: float, clock: Clock = time.monotonic):
        self.ref = ref
        self.total = total
        self.embedded = 0
        self.failures = 0
        self._interval = interval
        self._clock = clock
        self._started = self._last_logged = clock()

    @property
    def elapsed_seconds(self) -> float:
        return self._clock() - self._started

    @property
    def eta_seconds(self) -> float | None:
        """Seconds left at the rate so far; ``None`` before the first chunk is embedded."""
        if not self.embedded:
            return None
        return max(self.total - self.embedded, 0) * self.elapsed_seconds / self.embedded

    def record(self, embedded: int, failures: int) -> None:
        self.embedded += embedded
        self.failures += failures
        if self._clock() - self._last_logged >= self._interval:
            self.log()

    def log(self) -> None:
        self._last_logged = self._clock()
        eta = self.eta_seconds
        logger.info(
            "Embedding set '%s': %d/%d chunk(s) embedded, %d failure(s), %.0fs elapsed, ETA %s",
            self.ref,
            self.embedded,
            self.total,
            self.failures,
            self.elapsed_seconds,
            "unknown" if eta is None else f"{eta:.0f}s",
        )


@dataclass(frozen=True)
class BuildSettings:
    """How builds run; ``abort_after_failed_batches`` consecutive fully failed batches stop a build early."""

    max_attempts: int = 3
    progress_interval: float = 30.0
    abort_after_failed_batches: int = 5
    retry: RetryPolicy = field(default_factory=RetryPolicy)

    @classmethod
    def from_config(cls, config: Any) -> BuildSettings:
        return cls(
            max_attempts=config.kb_embedding_build_max_attempts,
            progress_interval=config.kb_embedding_build_progress_interval,
        )


@dataclass
class _BatchOutcome:
    vectors: dict[str, list[float]] = field(default_factory=dict)
    failures: dict[str, list[str]] = field(default_factory=lambda: defaultdict(list))  # error -> chunk ids

    @property
    def failed_count(self) -> int:
        return sum(len(chunk_ids) for chunk_ids in self.failures.values())


class _BuildAborted(Exception):
    """Too many consecutive batches failed; the provider is probably unavailable."""


class EmbeddingSetBuilder:
    """Builds one set with ``client``, whose model must be the set's."""

    def __init__(
        self,
        store: BaseEmbeddingSetStore,
        client: EmbeddingClient,
        settings: BuildSettings | None = None,
        *,
        clock: Clock = time.monotonic,
        sleep: Sleep = asyncio.sleep,
    ):
        self._store = store
        self._client = client
        self._settings = settings or BuildSettings()
        self._clock = clock
        self._sleep = sleep
        self._rate_limiter = RateLimiter(client.profile.max_batches_per_minute, clock, sleep)
        self._failed_batches = 0
        self._last_error: str | None = None
        self.progress: BuildProgress | None = None

    async def build(self, embedding_set: EmbeddingSet) -> EmbeddingSet:
        """Embed the set's missing and retryable chunks, then settle its status; return the set as stored."""
        if not embedding_set.matches(self._client.profile):
            raise EmbeddingSetError(f"Set '{embedding_set.ref}' cannot be built with '{self._client.ref}'")
        await self._call(self._store.retry_failed_chunks, embedding_set)
        await self._call(self._store.enqueue_missing_chunks, embedding_set)
        start = await self._call(self._store.progress, embedding_set)
        self.progress = BuildProgress(
            embedding_set.ref, start.pending + start.failed, self._settings.progress_interval, self._clock
        )
        self.progress.log()
        try:
            await self._embed_queue(embedding_set)
        except PERMANENT_ERRORS as exc:
            logger.error("Embedding set '%s' failed: %s", embedding_set.ref, exc)
            return await self._call(self._store.update_status, embedding_set, EmbeddingSetStatus.FAILED, str(exc))
        except _BuildAborted:
            logger.warning(
                "Embedding set '%s': stopped after %d failed batches in a row (last error: %s); the next build resumes",
                embedding_set.ref,
                self._failed_batches,
                self._last_error,
            )
        self.progress.log()
        return await self._settle(embedding_set)

    async def _call(self, method: Callable[..., T], *args: Any) -> T:
        """A store call, off the event loop so a build never stalls chat."""
        return await run_in_thread(method, *args)

    async def _embed_queue(self, embedding_set: EmbeddingSet) -> None:
        """Embed queued chunks until none is left, including chunks ingested while the build ran."""
        assert self.progress is not None
        while True:
            while chunks := await self._call(
                self._store.pending_chunks, embedding_set, self._client.profile.batch_size, self._settings.max_attempts
            ):
                await self._process(embedding_set, chunks)
            added = await self._call(self._store.enqueue_missing_chunks, embedding_set)
            if not added:
                return
            self.progress.total += added

    async def _process(self, embedding_set: EmbeddingSet, chunks: Sequence[ChunkText]) -> None:
        outcome = await self._embed(chunks)
        contents = {chunk.chunk_id: chunk.content for chunk in chunks}
        if outcome.vectors:
            await self._call(self._store.store_vectors, embedding_set, outcome.vectors, contents)
        for error, chunk_ids in outcome.failures.items():
            await self._call(self._store.mark_failed, embedding_set, chunk_ids, error, contents)
        assert self.progress is not None
        self.progress.record(len(outcome.vectors), outcome.failed_count)
        self._failed_batches = 0 if outcome.vectors else self._failed_batches + 1
        if self._failed_batches >= self._settings.abort_after_failed_batches:
            raise _BuildAborted

    async def _embed(self, chunks: Sequence[ChunkText]) -> _BatchOutcome:
        outcome = _BatchOutcome()
        result = await self._attempt([chunk.content for chunk in chunks], retry=True)
        if not isinstance(result, EmbeddingError):
            outcome.vectors.update(zip((chunk.chunk_id for chunk in chunks), result))
            return outcome
        if len(chunks) == 1:
            self._fail(outcome, chunks[0], result)
            return outcome
        # Isolate the chunk(s) the provider rejects; one attempt each, the batch was already retried.
        for chunk in chunks:
            single = await self._attempt([chunk.content], retry=False)
            if isinstance(single, EmbeddingError):
                self._fail(outcome, chunk, single)
            else:
                outcome.vectors[chunk.chunk_id] = single[0]
        return outcome

    async def _attempt(self, texts: list[str], *, retry: bool) -> list[list[float]] | EmbeddingError:
        """The vectors, or the request's error; a :data:`PERMANENT_ERRORS` one is raised."""
        try:
            return await self._request(texts, retry=retry)
        except PERMANENT_ERRORS:
            raise
        except EmbeddingError as exc:
            return exc

    def _fail(self, outcome: _BatchOutcome, chunk: ChunkText, exc: Exception) -> None:
        self._last_error = str(exc)
        outcome.failures[self._last_error].append(chunk.chunk_id)

    async def _request(self, texts: list[str], *, retry: bool) -> list[list[float]]:
        async def call() -> list[list[float]]:
            await self._rate_limiter.acquire()
            return await self._client.embed_documents(texts)

        if not retry:
            return await call()
        return await self._settings.retry.run(call, self._sleep)

    async def _settle(self, embedding_set: EmbeddingSet) -> EmbeddingSet:
        progress = await self._call(self._store.progress, embedding_set)
        if progress.complete:
            status, error = EmbeddingSetStatus.READY, None
        elif progress.embedded:
            status = EmbeddingSetStatus.DEGRADED
            error = f"{progress.failed} chunk(s) failed, {progress.pending} pending; last error: {self._last_error}"
        else:
            status, error = EmbeddingSetStatus.FAILED, self._last_error or "No chunk could be embedded"
        settled = await self._call(self._store.update_status, embedding_set, status, error)
        logger.info(
            "Embedding set '%s' is %s (%d/%d chunks)", settled.ref, status.value, progress.embedded, progress.total
        )
        return settled
