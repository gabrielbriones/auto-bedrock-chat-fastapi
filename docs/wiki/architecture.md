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

| Piece                 | Role                                                                                                                |
| --------------------- | ------------------------------------------------------------------------------------------------------------------- |
| `ModelRef`            | `(provider_id, model_id)`; string form `provider_id:model_id`. A bare id belongs to the default provider            |
| `ModelProfile`        | Provider-neutral description of one model: limits, capabilities, model family, chars/token override, pricing        |
| `ModelProvider`       | Adapter protocol (below)                                                                                            |
| `ProviderRegistry`    | Providers by id, the default provider, and `id`/`label` (the only provider data exposed to callers)                 |
| `loader.py`           | Loads and validates the provider list from `AUTOCHAT_PROVIDERS_FILE` / `AUTOCHAT_PROVIDERS` into `ProviderConfig`s  |
| `credentials.py`      | Resolves a provider's `credential_ref`: `ambient` or `env:<VAR>` (`secret_ref` is planned)                          |
| `bedrock.py`          | `BedrockProvider`: Amazon Bedrock through `ChatBedrockConverse`; supports embeddings                                |
| `openai.py`           | `OpenAIProvider` for the `openai` and `openai_compatible` types, on `langchain-openai` (optional `openai` extra)    |
| `bedrock_profiles.py` | The only importer of `langchain_aws.data._profiles` (the Bedrock profile table)                                     |
| `openai_profiles.py`  | The only importer of `langchain_openai.data._profiles`; maps its chat models to `ModelProfile`s (the `openai` type) |

Callers go through the registry: the chat graph (`_build_llm`, including the summarizer), the conversation
titler, the `/chat/health` probe, the feedback synthesizer, the KB embeddings client, model discovery and
tool-calling/prompt-caching capability checks. `get_provider_registry(chat_config)` builds the registry from
the administrator-declared provider list (loaded once by `loader.py`; see
[Configuration](configuration.md#llm-providers)), so each adapter gets its own region, credentials and options
from its `ProviderConfig`. The default provider's `default_model`, `fallback_model`, `available_models` and
`default_region` become the matching `ChatConfig` values. The list is deployment-controlled and never stored in
the database. `validate_config()` fails startup when no provider is configured, when an ambient Bedrock provider
finds no AWS credentials, or (with RAG enabled) when the knowledge base's embedding model belongs to a provider
without embeddings support (`supports_embeddings`; only Bedrock today). A provider of an OpenAI type without the
`langchain-openai` extra installed also fails startup.

### Adapter protocol

| Method                                  | Contract                                                                                                                   |
| --------------------------------------- | -------------------------------------------------------------------------------------------------------------------------- |
| `build_chat_model(ref, params, tools)`  | LangChain chat model (`ainvoke`/`astream`). Drop parameters the model rejects; bind `tools` only if supported              |
| `build_embeddings(ref)`                 | Client exposing `generate_embedding` / `generate_embeddings_batch`                                                         |
| `list_models()`                         | Static catalog as `ModelProfile`s                                                                                          |
| `get_profile(ref)`                      | The catalog profile of `ref`, or `None` when the provider has none                                                         |
| `default_profile(ref)`                  | Conservative profile (`is_default=True`) for a model without one (see [Model profiles](configuration.md#model-profiles))   |
| `accepts_model(ref)`                    | Whether `ref` may be configured or selected; checked by the config validators against the model's own provider             |
| `discover_models()`                     | Model ids invocable with the current credentials, or `None` when unknown (never raises)                                    |
| `capabilities(ref)`                     | `ModelCapabilities`: tool calling, temperature, max input/output tokens, prompt caching; defaults for unknown ids          |
| `health(ref)`                           | Minimal request; raise when the provider can't serve it                                                                    |
| `is_context_overflow(exc)`              | Whether `exc` means the context window was exceeded (drives emergency re-truncation and the fallback model)                |
| `retry_ref_for_error(ref, exc)`         | Another model to retry once with, or `None` (Bedrock: cross-region inference-profile id)                                   |
| `normalize_usage(usage_metadata)`       | `input_tokens`/`output_tokens` plus optional `cache_read_tokens`/`cache_write_tokens`; `{}` when the backend reported none |
| `response_info(ref, response_metadata)` | `ResponseInfo`: the response's model id and stop reason in Converse's vocabulary (`end_turn`, `tool_use`, `max_tokens`)    |
| `redact_error(exc)`                     | The error as text without credentials; used for logs, `ModelInvocationError` reasons and `/chat/health`                    |

`ChatModelParams` carries `max_tokens`, `temperature`, `top_p` and `read_timeout`; `None` omits a parameter.
Adapters only report `prompt_caching=True` when they accept Converse `cachePoint` blocks, so other providers
never receive them.

### The OpenAI adapter

`OpenAIProvider` builds `ChatOpenAI` clients for both OpenAI types; the types differ in configuration (`base_url` is
required for `openai_compatible`) and in the model catalog. The `openai` catalog is the chat models of
langchain-openai's profile table (read only by `openai_profiles.py`, which maps them to `ModelProfile`s), with the
entry's `models` merged in by id (a declared field overrides, a new id is added); the `openai_compatible` catalog is the
entry's `models` list alone. Model ids are strict whenever a catalog exists. Only `openai` providers are priced
(packaged prices, [Token Usage Tracking](token-usage-tracking.md#pricing)); `openai_compatible` cost is always `null`. It
sends only the
parameters a model's profile accepts, clamps `max_tokens`, requests usage on streams, and maps `finish_reason` to the
stop reasons the graph keys on. Context-overflow errors are recognized by code and by the usual OpenAI, vLLM and LiteLLM
wordings, so the emergency re-truncation and the same-provider fallback model work as for Bedrock. TLS, proxy, header,
timeout and retry options come from the entry; httpx clients are shared per TLS/proxy setup. See
[OpenAI-compatible providers](configuration.md#openai-compatible-providers) and the
[gateway guide](openai-compatible-gateway.md). Startup discovery runs per provider (`discover_models()`), and
`ChatConfig` keeps one set of discovered ids per provider.

### Model profiles and catalogs

Model metadata is read only through the model's own provider, keyed by `ModelRef`, so the same model id on two
providers has two independent profiles:

- `profile_for(model)` returns the catalog profile, or the provider's `default_profile()` for a model it has
  none for. Used for limits: truncation thresholds (`ChatConfig._scaled_truncation_threshold`), the context
  budget (max input/output tokens, model family, chars/token override), spill and artifact allowances.
- `find_profile_for(model)` returns the catalog profile or `None`. Used where "unknown" must stay unknown: the
  settings catalog (`name`, `supports_temperature`, `max_output_tokens`), the display name and the usage
  ledger's context fill.
- `model_is_cataloged(model)` backs the `model_id` / `fallback_model` / `available_models` validators and the
  `model_id` override. The provider list loader runs the same check for every entry, and requires a
  `fallback_model` to belong to the entry's own provider.
- These lookups use `get_catalog_registry()`, which tolerates a default provider whose type has no adapter yet;
  building models still requires a usable default (`get_provider_registry()`).

The Bedrock adapter builds its profiles from the langchain-aws table plus the overrides in
`model_capabilities.py` (`PROMPT_CACHE_PROFILES`, `CAPABILITY_OVERRIDES`). `model_capabilities.py` is part of the
Bedrock adapter; only the adapter and the Bedrock-only `cachePoint` code in `prompt_caching.py` call it.
Bedrock-only behaviour is skipped for other provider types: `default_region` resolution of bare ids, the
inference-profile retry, `cachePoint` blocks and `ListFoundationModels` discovery (which never filters models of
other providers out of the settings catalog). `validate_config()` logs a warning for each configured model whose
provider has no profile for it.

### Adding a provider type

1. Subclass `BaseModelProvider` (defaults for discovery, overflow detection, retry, usage, profile lookup,
   default profiles and catalog acceptance) and implement `build_chat_model`, `build_embeddings`, `list_models`
   and `health`; override `capabilities` only if it can't be derived from the catalog. Set `type`, and
   `supports_embeddings = True` only if `build_embeddings` works. A provider with an empty catalog accepts any
   model, with default limits.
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
