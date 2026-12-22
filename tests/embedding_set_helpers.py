"""Shared helpers of the embedding-set build and synchronization tests (XMGPLAT-12428)."""

from __future__ import annotations

from collections.abc import Iterator

from autolangchat.db.kb_sqlite import SQLiteKBStore
from autolangchat.embeddings import EmbeddingClient, EmbeddingSetStatus
from autolangchat.embeddings.build import BuildSettings, RetryPolicy
from autolangchat.providers import EmbeddingModelProfile, ModelRef

Status = EmbeddingSetStatus
SMALL = EmbeddingModelProfile(ModelRef("local", "small"), 3, batch_size=2)
OTHER = EmbeddingModelProfile(ModelRef("local", "other"), 3, batch_size=2)
LEGACY = EmbeddingModelProfile(ModelRef("bedrock", "amazon.titan-embed-text-v1"), 1536, batch_size=25)
NO_WAIT = BuildSettings(retry=RetryPolicy(attempts=2, base_delay=0, max_delay=0), progress_interval=3600)


class FakeClock:
    def __init__(self):
        self.now = 100.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


class ScriptedClient(EmbeddingClient):
    """Embeds every text as ``[1, 0, 0]``; fails texts in ``poison``, everything while ``down``."""

    def __init__(self, profile: EmbeddingModelProfile, *, poison=(), down=False, width=None):
        super().__init__(profile)
        self.poison = set(poison)
        self.down = down
        self.width = width or profile.dimensions
        self.batches: list[list[str]] = []

    async def _embed(self, texts, purpose):
        self.batches.append(texts)
        if self.down or self.poison & set(texts):
            raise RuntimeError("provider said no")
        return [[1.0] + [0.0] * (self.width - 1) for _ in texts]


def sqlite_kb(tmp_path) -> Iterator[SQLiteKBStore]:
    """A SQLite knowledge base for a ``kb`` fixture: ``yield from sqlite_kb(tmp_path)``."""
    store = SQLiteKBStore(str(tmp_path / "kb.db"))
    yield store
    store.close()


def seed(kb, count: int, *, legacy: bool = False) -> list[str]:
    kb.add_document("doc", "content")
    ids = [f"c{i}" for i in range(count)]
    for index, chunk_id in enumerate(ids):
        if legacy:
            kb.add_chunk(chunk_id, "doc", f"text {index}", [0.5] * 1536, index)
        else:
            kb.conn.execute(
                "INSERT INTO chunks (id, document_id, content, chunk_index) VALUES (?, 'doc', ?, ?)",
                (chunk_id, f"text {index}", index),
            )
    kb.conn.commit()
    return ids
