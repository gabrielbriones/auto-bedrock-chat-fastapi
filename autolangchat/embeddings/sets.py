"""Embedding sets: the knowledge-base vectors of one embedding model.

Vectors of different models are not comparable and often differ in width, so the knowledge base keeps one set per
``(provider id, embedding model)`` pair. Each set has its own vectors, width and lifecycle status, and tracks every
chunk's embedding status so a build can resume where it stopped.

Lifecycle::

    building --> ready | degraded | failed | orphaned
    ready    --> building | degraded | failed | orphaned
    degraded --> building | ready | failed | orphaned
    failed   --> building | orphaned
    orphaned --> building

``ready`` and ``degraded`` (some chunks failed and wait for a retry) sets are searchable. A set whose pair left the
configuration is ``orphaned``: kept, never searched, deleted only by an explicit admin action, and rebuilt
(``building``) if its pair comes back.
"""

from __future__ import annotations

import dataclasses
import json
from dataclasses import dataclass
from datetime import datetime
from enum import Enum

from ..exceptions import InvalidEmbeddingSetTransitionError
from ..providers.base import EmbeddingModelProfile, ModelRef


class EmbeddingSetStatus(str, Enum):
    BUILDING = "building"
    READY = "ready"
    DEGRADED = "degraded"
    FAILED = "failed"
    ORPHANED = "orphaned"

    @property
    def searchable(self) -> bool:
        return self in _SEARCHABLE

    def can_become(self, target: EmbeddingSetStatus) -> bool:
        """Whether a set in this status may move to ``target`` (staying put is always allowed)."""
        return target is self or target in _TRANSITIONS[self]


_SEARCHABLE = frozenset({EmbeddingSetStatus.READY, EmbeddingSetStatus.DEGRADED})

_ANY = frozenset(EmbeddingSetStatus)
_TRANSITIONS: dict[EmbeddingSetStatus, frozenset[EmbeddingSetStatus]] = {
    EmbeddingSetStatus.BUILDING: _ANY,
    EmbeddingSetStatus.READY: _ANY,
    EmbeddingSetStatus.DEGRADED: _ANY,
    EmbeddingSetStatus.FAILED: frozenset({EmbeddingSetStatus.BUILDING, EmbeddingSetStatus.ORPHANED}),
    EmbeddingSetStatus.ORPHANED: frozenset({EmbeddingSetStatus.BUILDING}),
}


class ChunkEmbeddingStatus(str, Enum):
    """Where one chunk stands in one set: waiting to be embedded, embedded, or failed (retried up to a limit)."""

    PENDING = "pending"
    EMBEDDED = "embedded"
    FAILED = "failed"


def profile_fingerprint(profile: EmbeddingModelProfile) -> str:
    """The profile settings besides model and width that change a document's vector; a set is built with one."""
    return json.dumps(
        {
            "document_prefix": profile.document_prefix,
            "max_input_tokens": profile.max_input_tokens,
            "request_dimensions": profile.request_dimensions,
        },
        sort_keys=True,
    )


@dataclass(frozen=True)
class EmbeddingSet:
    """One embedding set as stored; change its status with :meth:`transition_to` (through the store)."""

    id: int
    ref: ModelRef
    dimensions: int
    status: EmbeddingSetStatus
    error: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    fingerprint: str = ""

    @property
    def searchable(self) -> bool:
        return self.status.searchable

    def matches(self, profile: EmbeddingModelProfile) -> bool:
        """Whether vectors embedded with ``profile`` belong in this set (same model, width and preprocessing)."""
        return (
            profile.ref == self.ref
            and profile.dimensions == self.dimensions
            and profile_fingerprint(profile) == self.fingerprint
        )

    def transition_to(self, status: EmbeddingSetStatus, error: str | None = None) -> EmbeddingSet:
        """This set in ``status``; ``error`` describes a ``failed`` or ``degraded`` set and is cleared otherwise."""
        if not self.status.can_become(status):
            raise InvalidEmbeddingSetTransitionError(
                f"Embedding set '{self.ref}' cannot go from {self.status.value} to {status.value}"
            )
        return dataclasses.replace(self, status=status, error=error)


@dataclass(frozen=True)
class EmbeddingSetProgress:
    """Chunk counts of one set; ``total`` is every knowledge-base chunk (one the set does not track yet is pending)."""

    total: int
    embedded: int
    pending: int
    failed: int

    @property
    def complete(self) -> bool:
        return self.pending == 0 and self.failed == 0

    @property
    def fraction_embedded(self) -> float:
        return self.embedded / self.total if self.total else 1.0


@dataclass(frozen=True)
class ChunkText:
    """A chunk waiting to be embedded into a set."""

    chunk_id: str
    content: str
