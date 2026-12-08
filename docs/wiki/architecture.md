# Architecture

**autolangchat** is a FastAPI plugin that wires together an Amazon Bedrock LLM, a WebSocket transport layer, automatic tool generation from your OpenAPI spec, LangGraph-based state management, and optional RAG (knowledge base) capabilities.

---

## Component Overview

```
┌──────────────────────────────────────────────────────────────────────┐
│                         Your FastAPI App                            │
│                                                                     │
│  add_autolangchat(app) ──► registers routes & mounts static UI      │
└──────────────────────────────────────┬──────────────────────────────┘
                                       │
                                       ▼
┌──────────────────────────────────────────────────────────────────────┐
│                      websocket_handler.py                           │
│                       (Transport Layer)                             │
│  • Accept WebSocket connections                                     │
│  • Route message types (chat, auth, ping, history)                  │
│  • Restore checkpointed conversation state                          │
│  • Inject auth context + runtime callbacks into LangGraph           │
│  • Stream AI responses back to client                               │
└──────────────────────┬───────────────────────────────────────────────┘
                       │ ainvoke()
                       ▼
┌──────────────────────────────────────────────────────────────────────┐
│                        LangGraph StateGraph                         │
│                     (Orchestration Layer)                           │
│  • rag node        → optional KB retrieval + system prompt update   │
│  • preprocess node → token budget enforcement                       │
│  • llm node        → ChatBedrockConverse call + streaming           │
│  • tools node      → OpenAPI-backed tool execution loop             │
│  • citation_boost  → optional KB credibility boost (post-turn)      │
│  • token_usage     → optional per-turn usage recording (post-turn)  │
└──────────────────────────────────────────────────────────────────────┘

Optional RAG Components:
┌────────────────────────┐  ┌─────────────────────┐  ┌────────────────┐
│  content_crawler.py    │  │ embedding_pipeline  │  │  vector_db.py  │
│  Web / local crawler   │→ │  Text → embeddings  │→ │  SQLite-vec    │
└────────────────────────┘  └─────────────────────┘  └────────────────┘
```

---

## Key Modules

| Module                    | Role                                                                        |
| ------------------------- | --------------------------------------------------------------------------- |
| `plugin.py`               | Entry point — `add_autolangchat()` and `create_fastapi_with_autolangchat()` |
| `config.py`               | `ChatConfig` — all settings via Pydantic + `.env`                           |
| `defaults.py`             | Centralized default values (thresholds, timeouts, ratios)                   |
| `websocket_handler.py`    | WebSocket connection management, message routing                            |
| `graph/`                  | LangGraph state machine, nodes, routing, and checkpointing                  |
| `tool_manager.py`         | Converts OpenAPI spec to AI tools; executes tool calls                      |
| `auth_handler.py`         | Authentication types and credential management                              |
| `session_manager.py`      | In-memory session lifecycle management                                      |
| `artifacts.py`            | Scoped in-memory session artifacts with TTL, quotas and statistics          |
| `message_preprocessor.py` | Two-stage token budget management (truncation + summarization)              |
| `providers/`              | LLM providers: `ModelRef`, `ModelProvider` protocol, registry, adapters     |
| `rag/`                    | Web and local file crawler, chunking, and embedding generation              |
| `db/`                     | SQLite / Postgres stores for KB + feedback                                  |

---

## Request Flow

1. **Client** opens a WebSocket to `/chat/ws` (or configured path).
2. **WebSocket Handler** authenticates the session (optional) and awaits messages.
3. **User sends** a chat message → handler restores checkpointed history and appends the current user turn.
4. **LangGraph** optionally performs RAG retrieval and enriches the system prompt.
5. **preprocess node** ensures the message history fits within token budget.
6. **llm node** asks the model's provider for a chat model (`ChatBedrockConverse` for Bedrock) and calls it with messages + tools.
7. **If the model returns tool calls** → `ToolManager` executes HTTP requests to your API, results are appended, and the loop repeats (up to `max_tool_call_rounds`; individual-turn call count is unlimited by default but can be capped via `max_tool_calls`).
8. **citation_boost / token_usage nodes** run once the turn's final answer is ready — optional, config-gated post-turn bookkeeping (KB credibility boost, per-turn token-usage recording) that runs for every graph caller, not just the WebSocket handler.
9. **Final response** is streamed back to the client via WebSocket.

---

## Session Artifact Storage

`ChatSessionManager` owns a concrete, process-local `ArtifactStore`.
The WebSocket handler passes the store and a server-issued scope through
LangGraph's runtime `configurable` values; the store itself is never
checkpointed or placed in session metadata. Oversized tool results and user
messages are stored and replaced, in the checkpoint and the model input, by a
marker with a bounded preview (see Session artifacts); other oversized messages
are copied before preprocessing, without replacing the original message.

Artifacts are isolated by live connection and conversation, with reads
restricted to the active scope. TTL, quotas and lifecycle cleanup bound their
lifetime and payload bytes. Aggregate counters appear under `sessions.artifacts`
in `GET {chat_endpoint}/stats` (admin only), without handles, payloads or ownership identifiers.

Each live socket must stay on its owning worker. Stores are not shared across
workers or replicas, and reconnecting does not restore artifacts. Shared-backend
support, if needed, will be a separate future ticket; no backend abstraction is
required by the current implementation.

See [Session artifacts](session-artifacts.md) for configuration, cleanup rules,
counter semantics and deployment limitations.

---

## Skill Storage

Skills are admin-managed instruction sets kept in a database (`BaseSkillStore`, with SQLite and Postgres
backends). `AutoLangChatPlugin` builds the store in `__init__` via `create_skill_store(config)`, which infers
the backend and database from the stores the app already uses, opens it during `startup()` and closes it on
shutdown. If it cannot be built or opened, skills are disabled and chat is unaffected.

Two HTTP surfaces sit on the store: the admin routes (`/admin/skills*`, behind `require_admin`, registered
only when the admin API is enabled) and a user catalog (`GET {chat_endpoint}/skills/catalog`, enabled skills
without their instructions). Both resolve the store per request, because routes are registered before the
store is opened. Skills are independent of [Preset Prompts](preset-prompts), and nothing in the chat graph
loads them yet.

See [Skills](skills) for the model, limits, configuration and API.

---

## Provider Layer

Every LLM client is built by a provider adapter, never by the calling code. `autolangchat/providers/` holds:

| Piece              | Role                                                                                                               |
| ------------------ | ------------------------------------------------------------------------------------------------------------------ |
| `ModelRef`         | `(provider_id, model_id)`; string form `provider_id:model_id`. A bare id belongs to the default provider           |
| `ModelProvider`    | Adapter protocol (below)                                                                                           |
| `ProviderRegistry` | Providers by id, the default provider, and `id`/`label` (the only provider data exposed to callers)                |
| `loader.py`        | Loads and validates the provider list from `AUTOCHAT_PROVIDERS_FILE` / `AUTOCHAT_PROVIDERS` into `ProviderConfig`s |
| `credentials.py`   | Resolves a provider's `credential_ref`: `ambient` or `env:<VAR>` (`secret_ref` is planned)                         |
| `bedrock.py`       | `BedrockProvider`, the only adapter today                                                                          |

Callers go through the registry: the chat graph (`_build_llm`, including the summarizer), the conversation
titler, the `/chat/health` probe, the feedback synthesizer, the KB embeddings client, model discovery and
tool-calling/prompt-caching capability checks. `get_provider_registry(chat_config)` builds the registry from
the administrator-declared provider list (loaded once by `loader.py`; see
[Configuration](configuration.md#llm-providers)), so each adapter gets its own region, credentials and options
from its `ProviderConfig`. The default provider's `default_model`, `fallback_model`, `available_models` and
`default_region` become the matching `ChatConfig` values. The list is deployment-controlled and never stored in
the database. `validate_config()` fails startup when no provider is configured, when an ambient Bedrock provider
finds no AWS credentials, or (with RAG enabled) when the knowledge base's embedding model belongs to a provider
without embeddings support (`supports_embeddings`; only Bedrock today).

### Adapter protocol

| Method                                 | Contract                                                                                                          |
| -------------------------------------- | ----------------------------------------------------------------------------------------------------------------- |
| `build_chat_model(ref, params, tools)` | LangChain chat model (`ainvoke`/`astream`). Drop parameters the model rejects; bind `tools` only if supported     |
| `build_embeddings(ref)`                | Client exposing `generate_embedding` / `generate_embeddings_batch`                                                |
| `list_models()`                        | Static catalog as `ModelProfile`s (minimal until the provider-neutral profile lands)                              |
| `discover_models()`                    | Model ids invocable with the current credentials, or `None` when unknown (never raises)                           |
| `capabilities(ref)`                    | `ModelCapabilities`: tool calling, temperature, max input/output tokens, prompt caching; defaults for unknown ids |
| `health(ref)`                          | Minimal request; raise when the provider can't serve it                                                           |
| `is_context_overflow(exc)`             | Whether `exc` means the context window was exceeded (drives emergency re-truncation and the fallback model)       |
| `retry_ref_for_error(ref, exc)`        | Another model to retry once with, or `None` (Bedrock: cross-region inference-profile id)                          |
| `normalize_usage(usage_metadata)`      | `input_tokens`/`output_tokens` plus optional `cache_read_tokens`/`cache_write_tokens`                             |

`ChatModelParams` carries `max_tokens`, `temperature`, `top_p` and `read_timeout`; `None` omits a parameter.
Adapters only report `prompt_caching=True` when they accept Converse `cachePoint` blocks, so other providers
never receive them.

### Adding a provider type

1. Subclass `BaseModelProvider` (defaults for discovery, overflow detection, retry and usage) and implement
   `build_chat_model`, `build_embeddings`, `list_models`, `capabilities` and `health`. Set `type`, and `supports_embeddings = True` only if `build_embeddings` works.
2. Resolve secrets with `resolve_credential(config.credential_ref)`; never log or return them.
3. Register the factory: `register_provider_type("<type>", lambda config, settings: MyProvider(config, settings))`.
4. Add the type's options to the entry schema in `loader.py` (`_ENTRY_TYPES`) if it needs any, then add an entry with that `type` to the provider list. Graph, handler and synthesizer code need no changes.

---

## Supported Models

| Model Family          | Example Model ID                               | Parser                   |
| --------------------- | ---------------------------------------------- | ------------------------ |
| Claude 4.x            | `us.anthropic.claude-sonnet-4-5-20250929-v1:0` | `ClaudeParser`           |
| Claude 3.x            | `us.anthropic.claude-3-5-sonnet-20241022-v2:0` | `ClaudeParser`           |
| GPT OSS (via Bedrock) | `openai.gpt-oss-*`                             | `GPTParser`              |
| Llama                 | `meta.llama3-8b-instruct-v1:0`                 | `LlamaParser`            |
| Titan                 | `amazon.titan-text-express-v1`                 | `ClaudeParser` (default) |

Model routing is based on the `model_id` prefix. Unknown models fall back to `ClaudeParser`. Model-specific parsing is handled by the `parsers/` subpackage.
