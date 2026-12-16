# Token Usage Tracking

> This feature _records_ per-turn token counts for observability/billing; it
> does not affect model behavior, context-window budgeting, or truncation.
> See [Token Management](token-management) for the context-window budget
> system.

Every chat turn reports its usage in the `ai_response` WebSocket payload's
`metadata.usage` — the sum of **every** AI call the turn caused (chat rounds,
retries, summarization chunks and the conversation title) plus an estimated
cost — whether or not persistence is enabled. When enabled, the plugin
additionally persists those counts per turn and per call to a
`TokenUsageStore` backend (SQLite or Postgres), so they can be queried later
for usage dashboards, cost attribution, or auditing.

---

## Enabling

Token usage recording is **off by default**. Enable it by setting:

```bash
AUTOCHAT_TOKEN_USAGE_ENABLED=true
```

The storage backend defaults to **SQLite** so no database setup is required
for local development. To use Postgres in production, set:

```bash
AUTOCHAT_TOKEN_USAGE_STORAGE_TYPE=postgres
AUTOCHAT_TOKEN_USAGE_POSTGRES_URL=postgresql://token_usage:secret@db:5432/token_usage
```

If `AUTOCHAT_TOKEN_USAGE_POSTGRES_URL` is not set, the store falls back to
`AUTOCHAT_FEEDBACK_POSTGRES_URL`, then `AUTOCHAT_KB_POSTGRES_URL`, so a single
Postgres instance can host all three schemas. Likewise, when
`token_usage_storage_type=sqlite` and `AUTOCHAT_TOKEN_USAGE_DATABASE_PATH` is
unset, the SQLite backend falls back to `AUTOCHAT_FEEDBACK_DATABASE_PATH`,
then `KB_DATABASE_PATH`.

The optional [postgres] extra is required for the Postgres backend:

```bash
pip install "autolangchat[postgres]"
```

When enabled, the FastAPI plugin opens the backend on startup and closes it
on shutdown. If open fails (DB unreachable), token usage recording is
disabled in-place and the rest of the app keeps working — chat responses are
still delivered normally, just without the persisted record for that turn.

### Configuration reference

| Setting                     | Env var                              | Default  | Notes                                                                                          |
| --------------------------- | ------------------------------------ | -------- | ---------------------------------------------------------------------------------------------- |
| `token_usage_enabled`       | `AUTOCHAT_TOKEN_USAGE_ENABLED`       | `false`  | Master switch                                                                                  |
| `token_usage_storage_type`  | `AUTOCHAT_TOKEN_USAGE_STORAGE_TYPE`  | `sqlite` | `sqlite` (zero-config) or `postgres`                                                           |
| `token_usage_database_path` | `AUTOCHAT_TOKEN_USAGE_DATABASE_PATH` | `None`   | SQLite file path; falls back to `feedback_database_path`, then `KB_DATABASE_PATH`              |
| `token_usage_postgres_url`  | `AUTOCHAT_TOKEN_USAGE_POSTGRES_URL`  | `None`   | Falls back to `AUTOCHAT_FEEDBACK_POSTGRES_URL`, then `AUTOCHAT_KB_POSTGRES_URL`                |
| `token_usage_write_timeout` | `AUTOCHAT_TOKEN_USAGE_WRITE_TIMEOUT` | `5.0`    | Seconds before a usage write is abandoned and queued for retry (turn still completes normally) |
| `pricing_table`             | `AUTOCHAT_PRICING_TABLE`             | `None`   | JSON pricing table replacing the packaged one (see [Pricing](#pricing))                        |

---

## Per-turn usage and cost

Every plugin-owned AI call caused by a turn is recorded as one **usage event**
in a per-turn `UsageLedger` (`autolangchat/usage/ledger.py`), passed to the
graph as `config["configurable"]["usage_ledger"]`:

| `purpose`       | Recorded by                                                                                                                        |
| --------------- | ---------------------------------------------------------------------------------------------------------------------------------- |
| `chat`          | `llm_call_node`, once per tool-call round                                                                                          |
| `retry`         | `llm_call_node`, for emergency re-truncation, fallback-model and inference-profile retries (with the model that actually answered) |
| `summarization` | `MessagePreprocessor`, once per AI summarization chunk                                                                             |
| `title`         | The WebSocket handler's conversation auto-titling                                                                                  |

Each event carries `turn_id`, `model_family`, `model_id`, `provider_id`,
`input_tokens`, `output_tokens`, `cache_read_tokens`, `cache_write_tokens` and
a timestamp. `provider_id` is the LLM backend that served the call (distinct
from `model_family`, the model vendor) and is written for every invocation,
including titling, summarization and retries; it defaults to the provider the
`model_id` belongs to (`provider_id:model_id`, or the default provider for a bare id).
Measurement happens regardless of `token_usage_enabled`; that setting only
controls persistence. Callers that invoke the graph without a ledger get a
single `chat` event built from the turn's accumulated metadata. Those totals
no longer say which model or cache TTL each round used, so that turn's
estimated cost is always unknown (`null`).

`token_usage_node` sums the ledger, prices it and attaches the result to the
final assistant message as `metadata.usage`, which the WebSocket handler sends
in `ai_response.metadata.usage`:

```json
{
  "input_tokens": 1320,
  "output_tokens": 280,
  "cache_read": 400,
  "cache_write": 0,
  "by_purpose": { "chat": { "input_tokens": 1320, "output_tokens": 280 } },
  "estimated_cost": 0.00792,
  "currency": "USD",
  "final": false
}
```

`by_purpose` splits the input/output totals by the purpose of each call
(`chat`, `summarization`, `retry`, `title`, `embedding`), listing only the
purposes that made a call; the chat UI shows it in the
[usage label tooltip](chat-ui.md#per-message-usage-label).

`context` (`{"used_tokens", "max_tokens"}`) says how full the conversation
leaves the model's input window: the latest `chat`/`retry` call's
`input_tokens + output_tokens` (what the next turn starts from) against the
model profile's `max_input_tokens`. It is omitted when that window is unknown,
when the turn made no chat call, and for callers without a per-call ledger
(whose summed metadata cannot say how big the latest prompt was).

### Final vs pending

The conversation title is generated after `ai_response` is sent, so on the
turn that creates a conversation the live summary is **pending**
(`final: false`). Once the title call finishes (or is skipped because the
conversation already has a title), the handler records the `title` event,
upserts the turn's row with `final = true` and sends a
[`usage_updated`](websocket-client.md#usage_updated) frame carrying the final
totals. Every other turn is `final: true` straight away.

The checkpointed assistant message keeps the pending summary: checkpoints are
shared across workers, so rewriting one after the turn could overwrite a turn
running elsewhere. The final summary is instead stored on the conversation's
row in the conversation store (`final_usage`, keyed by message id), whether or
not usage persistence is enabled, and `conversation_load`, `history` and
`GET /conversations/{id}/messages` return it in place of the pending one.

Stand-alone admin synthesis (`FeedbackSynthesizer`) is never recorded into a
chat turn: each synthesis or ingestion operation collects its calls in its own
short-lived ledger, logs the totals when it ends and then releases it.

### Pricing

`autolangchat/usage/pricing.py` prices each event with its own model, so a
fallback-model retry is billed at the fallback model's rate. Rates come from
the packaged, versioned `autolangchat/usage/pricing.json`, or from
`AUTOCHAT_PRICING_TABLE` when set:

```json
{
  "pricing_revision": "2026-11-17-v2",
  "currency": "USD",
  "models": {
    "anthropic:anthropic.claude-sonnet-4-5-20250929-v1:0": {
      "input_per_million": 3.0,
      "output_per_million": 15.0,
      "cache_read_per_million": 0.3,
      "cache_write_per_million": 3.75,
      "cache_write_1h_per_million": 6.0
    }
  }
}
```

Keys are `family:model_id`, where `family` is the lowercase model family from
the Bedrock model id (`anthropic`, `openai`, …); a region-prefixed inference-profile id
(`us.anthropic.…`) falls back to the bare model's entry when it has no entry of
its own. The same model id can be served by more than one provider, so a table
may also scope prices to a provider under `providers.<provider_id>.models`
(same `family:model_id` keys and rate fields). An event is priced from its
provider's entry first and falls back to the model-only `models` entry, so
existing tables keep working unchanged:

```json
{
  "pricing_revision": "2026-12-08-v1",
  "currency": "USD",
  "models": {
    "openai:gpt-5.5": {
      "input_per_million": 5.0,
      "output_per_million": 30.0,
      "cache_read_per_million": 0.5,
      "cache_write_per_million": 5.0
    }
  },
  "providers": {
    "openai-eu": {
      "models": {
        "openai:gpt-5.5": {
          "input_per_million": 4.0,
          "output_per_million": 24.0,
          "cache_read_per_million": 0.4,
          "cache_write_per_million": 4.0
        }
      }
    }
  }
}
```

**Prices declared in the provider list.** Only `openai` provider entries are priced (see below). A model in the entry's
`models` can carry its own `pricing` (`input_per_million`, `output_per_million`, optional `cache_read_per_million`,
`cache_write_per_million`, `currency`; see [Configuration](configuration#openai-provider)). These are added to the table
under `providers.<provider_id>.models`, keyed `family:model_id` (`openai` unless the model declares a `family`), so they
apply to that provider only and take precedence over the packaged model-only prices. An explicit
`AUTOCHAT_PRICING_TABLE` wins on conflict: an entry it has for the same model, provider-scoped or not, is kept. Cached
tokens are priced at the input rate unless the cache rates are declared, because an entry without cache rates would
make every turn's cost unknown. A declared model without `pricing` keeps its packaged price, if any. Explicit table
entries are matched the way prices are looked up, so an entry for `anthropic.claude-sonnet-5` also wins over a declared
`us.anthropic.claude-sonnet-5`. A call whose backend reported no usage, or only one of the input and output counts,
makes the whole turn's cost `null`.

**Upstream OpenAI prices.** The packaged table also prices the models of the `openai` provider type, under plain ids
(`openai:gpt-4o`, not the Bedrock `openai:openai.gpt-…` ids): the standard-tier list prices, with the long-context tier
(above 272k input tokens) where OpenAI has one. A model without a published cached-input rate is priced at its input
rate for cache reads, and cache writes use the 30-minute write rate, else the input rate. Models that are not listed
(for example `gpt-5` or `o3`) have a `null` cost until a price is added to `pricing.json` or declared in the entry.

**`openai_compatible` providers are never priced.** Their cost is always `null`, never zero: a gateway's model id says
nothing about what it costs, even when it matches a packaged one. This applies whatever table is in use, `pricing` in
their `models` is rejected at startup, and entries scoped to such a provider under `providers.<provider_id>` are
ignored.

If **any** event in a turn uses a model missing from the table, the
estimate is unknown: `estimated_cost` is `null` (never `0`) and
`estimated_cost_micros` is stored as `NULL`; the admin routes and dashboard
report such turns as unpriced rather than free. Uncached input is priced as
`input_tokens - cache_read_tokens - cache_write_tokens` (see
[Prompt-cache tokens](#prompt-cache-tokens)). Cache writes made with the
one-hour TTL (`prompt_cache_ttl="1h"`) are priced at
`cache_write_1h_per_million`; the estimate is unknown when a table entry lacks
that rate and the turn wrote one-hour cache entries. The packaged table only lists
models with published rates; set `AUTOCHAT_PRICING_TABLE` to price others.

Models whose price rises with prompt size (Claude Haiku 5.5 above 100k input
tokens, OpenAI GPT-6 family above 272k) carry a `long_context` block with an
`above_input_tokens` threshold and the rates that replace the base ones. Each
call is tiered on its own, and its prompt size is its whole `input_tokens`
(cache reads and writes included):

```json
"anthropic:anthropic.claude-haiku-5-5": {
  "input_per_million": 0.1,
  "output_per_million": 0.5,
  "cache_read_per_million": 0.01,
  "cache_write_per_million": 0.125,
  "cache_write_1h_per_million": 0.2,
  "long_context": {
    "above_input_tokens": 100000,
    "input_per_million": 0.5,
    "output_per_million": 2.5,
    "cache_read_per_million": 0.05,
    "cache_write_per_million": 0.625,
    "cache_write_1h_per_million": 1.0
  }
}
```

Packaged rates are the model vendors' published list prices (Anthropic and OpenAI
API). Amazon Bedrock bills OpenAI and Anthropic models itself, and its
regional endpoints can carry a premium, so treat the estimate as indicative.

---

## What gets recorded

For each chat turn, one `token_usage` row is written with:

- `id` — the stable message id also sent to the client as `ai_response.message_id`
- `session_id`, `user_id` — turn context (`user_id` is `None` for anonymous sessions)
- `model_id` — the model that actually produced the response (reflects fallback-model substitution, if triggered)
- `provider_id` — the provider that served the turn's chat model; the id is stored as written, so rows of a provider that is later removed keep it
- `input_tokens`, `output_tokens` — summed over every usage event of the turn
- `cache_read_tokens`, `cache_write_tokens` — prompt-cache tokens for that turn (see [Prompt-cache tokens](#prompt-cache-tokens)); `0` when nothing was cached
- `estimated_cost_micros`, `currency`, `pricing_revision` — the cost estimate in millionths of `currency`; `NULL` when any model was unpriced
- `final` — `false` while the title call is still pending
- `turn_ts` — when the turn's first AI call happened

and one `token_usage_events` row per usage event (`id` is the event id,
plus `turn_id`, `purpose`, `model_family`, `model_id`, `provider_id`, the four
token counts and `event_ts`). Databases created by earlier releases had the
`model_family` column named `provider`; it is renamed on startup (see the migration note in
[Configuration](configuration.md#dynamic-parameter-overrides)).

### `provider_id` migration

`token_usage.provider_id` and `token_usage_events.provider_id` are added on
startup to databases that predate them, in both SQLite and Postgres, and
`feedback.provider_id` is added the same way. Rows written before the column
existed are backfilled with the **default provider's id** (`bedrock`): every
earlier call went through the one Bedrock backend, so that is the accurate
attribution (no `legacy` marker is used). The migration is idempotent — it only
adds a missing column and only updates rows whose `provider_id` is `NULL`, so
re-running it, or running it on a fresh database, changes nothing. Stored ids
are never rewritten, so rows of a provider that is later removed from the
configuration are kept and still render (admin routes show the raw id as the
label). If you provision Postgres separately (`init_schema=False`), re-apply
`token_usage_schema.sql` and `feedback_schema.sql` and run the `UPDATE ... SET
provider_id = 'bedrock' WHERE provider_id IS NULL` statements from their
comments. Conversation metadata does not store a model id, so no conversation
migration is needed.

`record_turn` is an upsert keyed on `id`: a pending row is replaced by the
final one, while a final row is never overwritten, so retried writes are
idempotent. Event writes ignore event ids that already exist. A failed write
is logged and kept in a bounded in-memory retry queue (oldest dropped when
full), and one queued write is replayed after each successful write — a token-usage write failure
never prevents the chat response from being delivered.

## Prompt-cache tokens

With [prompt caching](configuration.md#prompt-caching) enabled, part of a
turn's input is read from or written to the Bedrock prompt cache, and each of
those is billed at its own rate. Bedrock's Converse API reports them
separately (`inputTokens` excludes cached tokens), while LangChain's
`usage_metadata` folds all three into `input_tokens` and breaks the cached part
out in `input_token_details`. The chat graph keeps that convention:

| Field                | Meaning                                                                         |
| -------------------- | ------------------------------------------------------------------------------- |
| `input_tokens`       | **All** prompt tokens: uncached + cache read + cache write                      |
| `cache_read_tokens`  | Prompt tokens served from the cache (`input_token_details.cache_read`)          |
| `cache_write_tokens` | Prompt tokens written to the cache (`cache_creation`, or the per-TTL breakdown) |
| `output_tokens`      | Generated tokens                                                                |

So uncached input is `input_tokens - cache_read_tokens - cache_write_tokens`,
and an estimated cost is:

```text
uncached × input price + cache_read × cache-read price
  + cache_write × cache-write price + output_tokens × output price
```

Totals that add `input_tokens + output_tokens` (e.g. the top-users ranking)
already include cached tokens, so the cache columns must not be added on top.
The streaming and non-streaming paths report identical counts. The counts appear
in the `ai_response` metadata (top-level totals and the per-call `usage` object,
see [WebSocket Client](websocket-client.md)), in the stored rows, in every
`/admin/tokens/*` response, and as separate **Cache read** / **Cache write**
columns on the admin usage dashboard.

Existing token-usage tables gain the new columns automatically the next time
the store opens: SQLite always migrates on open (`ALTER TABLE ... ADD COLUMN`
for each missing column); Postgres applies `ADD COLUMN IF NOT EXISTS` with the
rest of its schema bootstrap. Rows written before `final` existed default to
`final = true`. The `token_usage_events` table is created by the schema
bootstrap (`init_schema=True`); deployments that provision DDL themselves must
apply the updated `token_usage_schema*.sql`.

## Recording mechanism

Recording happens inside the compiled LangGraph `chat_graph` itself, in a
terminal `token_usage_node` (runs after `citation_boost`, before `END`) —
not in the WebSocket transport layer. This means _any_ caller of
`chat_graph.ainvoke()` gets its usage summarized and recorded, not just
`WebSocketChatHandler` (e.g. a standalone script, a batch job, or a future
REST endpoint). The usage summary is always attached; persistence is a no-op
unless all of the following are present in `config["configurable"]`:

| Key                 | Required | Notes                                                    |
| ------------------- | -------- | -------------------------------------------------------- |
| `token_usage_store` | required | A `BaseTokenUsageStore` instance. Absent/`None` ⇒ no-op. |
| `chat_config`       | required | Must have `token_usage_enabled=True`.                    |
| `session_id`        | optional | Falls back to `thread_id` when omitted.                  |
| `user_id`           | optional | Falls back to `None` (anonymous) when omitted.           |

`token_usage_store` and `chat_config` don't need to be passed on every
`ainvoke()` call: `build_chat_graph(config, tool_manager, token_usage_store)`
accepts the store once at graph-build time and injects it into every node
call automatically (the same mechanism already used for `chat_config` and
`tool_manager`). `AutoLangChatPlugin` wires its own
`self._token_usage_store` in this way, so **any** app built on
`plugin.chat_graph` — the WebSocket handler, or another component invoking
`plugin.chat_graph.ainvoke()` directly — gets usage recorded with no extra
wiring. `session_id`/`user_id` are still per-turn and must come from each
call's own `configurable` dict (or are left to fall back to `thread_id`/
`None`). A caller building its own bare graph via `build_chat_graph(config)`
(e.g. a standalone script with no plugin) can still override
`token_usage_store` per-call via `config["configurable"]["token_usage_store"]`
— see `autolangchat/graph/nodes/token_usage.py` and `autolangchat/graph/graph.py`.

## Querying the recorded data

Once enabled, recorded rows can be queried through the
`/admin/tokens/*` endpoints (per-model summary, per-user history,
per-day aggregates, and top-users ranking) — see
[Admin API — Token Usage Analytics](admin-api#token-usage-analytics).
Per-turn rows include `turn_id`, `estimated_cost_micros`, `currency`,
`pricing_revision` and `final`; aggregates include the summed
`estimated_cost_micros` of priced turns, its `currency` and
`unpriced_turn_count`. The summed cost and `currency` are `null` when the
priced turns in a row span more than one currency.
Those routes are only registered when a token-usage store is configured,
mirroring the Feedback/KB admin route groups.

## Out of scope

Embedding-token tracking is not implemented: the Bedrock Titan and Cohere
embedding APIs used by the [RAG feature](rag-feature) don't return a token
count in their response bodies, so no `embedding` events are recorded yet.
