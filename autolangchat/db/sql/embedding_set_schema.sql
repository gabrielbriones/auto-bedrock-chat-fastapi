-- Embedding sets (one per embedding model) and each chunk's embedding status in each set.
-- Vectors live in one table per set (kb_vectors_<id>), created by PgVectorEmbeddingSetStore.

CREATE TABLE IF NOT EXISTS embedding_sets (
    id          SERIAL PRIMARY KEY,
    provider_id TEXT NOT NULL,
    model_id    TEXT NOT NULL,
    dimensions  INTEGER NOT NULL CHECK (dimensions > 0),
    status      TEXT NOT NULL CHECK (status IN ('building', 'ready', 'degraded', 'failed', 'orphaned')),
    error       TEXT,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    fingerprint TEXT NOT NULL DEFAULT '',
    UNIQUE (provider_id, model_id)
);

CREATE TABLE IF NOT EXISTS embedding_set_chunks (
    set_id     INTEGER NOT NULL REFERENCES embedding_sets(id) ON DELETE CASCADE,
    chunk_id   TEXT NOT NULL REFERENCES chunks(id) ON DELETE CASCADE,
    status     TEXT NOT NULL CHECK (status IN ('pending', 'embedded', 'failed')),
    attempts   INTEGER NOT NULL DEFAULT 0,
    error      TEXT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (set_id, chunk_id)
);

CREATE INDEX IF NOT EXISTS idx_embedding_set_chunks_queue ON embedding_set_chunks(set_id, status, attempts, chunk_id);
CREATE INDEX IF NOT EXISTS idx_embedding_set_chunks_chunk ON embedding_set_chunks(chunk_id);

-- One-time migrations, recorded apart from the (deletable) sets.
CREATE TABLE IF NOT EXISTS embedding_set_migrations (
    name         TEXT PRIMARY KEY,
    provider_id  TEXT,
    model_id     TEXT,
    completed_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
