-- ---------------------------------------------------------------------------
-- Token Usage Storage Backend
--
-- Schema for the `token_usage` table that backs TokenUsageStore.
--
-- This file is the canonical DDL artifact:
--   * The database-provisioning task can apply it directly with `psql`.
--   * `PostgresTokenUsageStore._apply_schema()` reads and executes this file
--     at startup so dev/test environments self-bootstrap (mirrors
--     `feedback_schema.sql` / `PostgresFeedbackStore._apply_schema()`).
--
-- All statements are idempotent (`IF NOT EXISTS`) and safe to re-run.
-- ---------------------------------------------------------------------------

-- ---------------------------------------------------------------------------
-- Token usage table
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS token_usage (
    -- `id` is always supplied by the caller (the stable message_id, see
    -- PostgresTokenUsageStore.record_turn) as a plain string, matching the
    -- SQLite schema's `id TEXT PRIMARY KEY`. No server-side UUID default or
    -- pgcrypto extension is required.
    id                  TEXT PRIMARY KEY,

    -- Turn context
    session_id          TEXT        NOT NULL,
    user_id             TEXT,

    -- Model that produced this turn's response
    model_id            TEXT        NOT NULL,

    -- Per-turn token counts (accumulated across tool-call rounds upstream
    -- in llm_call_node before being recorded here)
    input_tokens        INTEGER     NOT NULL CHECK (input_tokens >= 0),
    output_tokens       INTEGER     NOT NULL CHECK (output_tokens >= 0),

    turn_ts             TIMESTAMPTZ NOT NULL DEFAULT now(),

    -- Prompt-cache token counts. Both are SUBSETS of input_tokens (which is
    -- the total prompt-token count including cached tokens), so uncached
    -- input = input_tokens - cache_read_tokens - cache_write_tokens.
    cache_read_tokens   INTEGER     NOT NULL DEFAULT 0 CHECK (cache_read_tokens >= 0),
    cache_write_tokens  INTEGER     NOT NULL DEFAULT 0 CHECK (cache_write_tokens >= 0)
);

-- Migration: add prompt-cache columns to tables created before they existed
-- (idempotent; no-op on fresh deployments).
ALTER TABLE token_usage
ADD COLUMN IF NOT EXISTS cache_read_tokens INTEGER NOT NULL DEFAULT 0 CHECK (cache_read_tokens >= 0);

ALTER TABLE token_usage
ADD COLUMN IF NOT EXISTS cache_write_tokens INTEGER NOT NULL DEFAULT 0 CHECK (cache_write_tokens >= 0);

-- Migration: per-turn cost estimate and pending/final state. Rows written
-- before `final` existed were complete when written, hence DEFAULT TRUE.
ALTER TABLE token_usage
ADD COLUMN IF NOT EXISTS estimated_cost_micros BIGINT CHECK (estimated_cost_micros IS NULL OR estimated_cost_micros >= 0);

ALTER TABLE token_usage
ADD COLUMN IF NOT EXISTS currency TEXT;

ALTER TABLE token_usage
ADD COLUMN IF NOT EXISTS pricing_revision TEXT;

ALTER TABLE token_usage
ADD COLUMN IF NOT EXISTS final BOOLEAN NOT NULL DEFAULT TRUE;

CREATE INDEX IF NOT EXISTS idx_token_usage_turn_ts
    ON token_usage (turn_ts DESC);

CREATE INDEX IF NOT EXISTS idx_token_usage_session
    ON token_usage (session_id);

CREATE INDEX IF NOT EXISTS idx_token_usage_user_turn_ts
    ON token_usage (user_id, turn_ts DESC);

-- One row per AI invocation attributed to a turn (chat, retry,
-- summarization, title, embedding). `id` is the client-generated event id,
-- so replayed writes are ignored.
CREATE TABLE IF NOT EXISTS token_usage_events (
    id                  TEXT PRIMARY KEY,
    turn_id             TEXT        NOT NULL,
    purpose             TEXT        NOT NULL,
    model_family        TEXT        NOT NULL,
    model_id            TEXT        NOT NULL,
    input_tokens        INTEGER     NOT NULL CHECK (input_tokens >= 0),
    output_tokens       INTEGER     NOT NULL CHECK (output_tokens >= 0),
    cache_read_tokens   INTEGER     NOT NULL DEFAULT 0 CHECK (cache_read_tokens >= 0),
    cache_write_tokens  INTEGER     NOT NULL DEFAULT 0 CHECK (cache_write_tokens >= 0),
    -- Subset of cache_write_tokens written with the one-hour TTL.
    cache_write_1h_tokens INTEGER   NOT NULL DEFAULT 0 CHECK (cache_write_1h_tokens >= 0),
    event_ts            TIMESTAMPTZ NOT NULL
);

-- Migration: tables created before `provider` was renamed to `model_family`
-- (the model vendor; "provider" now means the LLM backend). RENAME COLUMN has
-- no IF EXISTS form, so guard on information_schema to stay idempotent.
DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = current_schema()
          AND table_name = 'token_usage_events'
          AND column_name = 'provider'
    ) AND NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = current_schema()
          AND table_name = 'token_usage_events'
          AND column_name = 'model_family'
    ) THEN
        ALTER TABLE token_usage_events RENAME COLUMN provider TO model_family;
    END IF;
EXCEPTION
    -- Another instance starting at the same time renamed it between the check and the ALTER.
    WHEN undefined_column THEN NULL;
END $$;

-- Migration: tables created before the one-hour cache-write column existed.
ALTER TABLE token_usage_events
ADD COLUMN IF NOT EXISTS cache_write_1h_tokens INTEGER NOT NULL DEFAULT 0 CHECK (cache_write_1h_tokens >= 0);

-- Migration: LLM backend that served the call. The store backfills NULLs with 'bedrock'; do it by hand if using psql.
ALTER TABLE token_usage
ADD COLUMN IF NOT EXISTS provider_id TEXT;

ALTER TABLE token_usage_events
ADD COLUMN IF NOT EXISTS provider_id TEXT;

CREATE INDEX IF NOT EXISTS idx_token_usage_events_turn
    ON token_usage_events (turn_id);
