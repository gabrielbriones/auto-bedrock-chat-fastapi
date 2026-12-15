# WebSocket Client

The `examples/websockets/interactive.py` script is a ready-to-use Python WebSocket client for the AI chat endpoint. It supports all authentication methods and can be used interactively or programmatically.

---

## Installation

```bash
pip install websockets
```

---

## Quick Start

### Interactive Chat (No Auth)

```bash
python examples/websockets/interactive.py
```

### Interactive Chat (Bearer Token)

```bash
python examples/websockets/interactive.py --auth bearer --token YOUR_TOKEN
```

### Demo Mode (Predefined Messages)

```bash
python examples/websockets/interactive.py --demo --auth bearer --token YOUR_TOKEN
```

---

## Authentication Examples

### Bearer Token

```bash
python interactive.py --url ws://localhost:8000/chat/ws \
  --auth bearer --token "sk-1234567890"
```

### API Key

```bash
python interactive.py --auth api_key \
  --api-key "your-api-key" \
  --api-key-header "Authorization"
```

### Basic Auth

```bash
python interactive.py --auth basic \
  --username user@example.com \
  --password "password123"
```

### OAuth2 Client Credentials

```bash
python interactive.py \
  --auth oauth2 \
  --client-id "your-client-id" \
  --client-secret "your-client-secret" \
  --token-url "https://oauth.example.com/token" \
  --scope "read write"
```

---

## Interactive Commands

Once connected, type any of these commands:

| Command                      | Description                                                                  |
| ---------------------------- | ---------------------------------------------------------------------------- |
| `<message>`                  | Send a chat message                                                          |
| `/history`                   | Retrieve conversation history                                                |
| `/clear`                     | Clear conversation history                                                   |
| `/model [provider_id:]model` | Switch the model/provider for this session (no argument: the server default) |
| `/providers`                 | List the configured providers                                                |
| `/models <provider_id>`      | List the models selectable on a provider, as written after `/model`          |
| `/ping`                      | Test connection                                                              |
| `/logout`                    | Log out                                                                      |
| `/quit`                      | Disconnect and exit                                                          |

---

## Programmatic Usage

### Basic Client

```python
import asyncio
from interactive import WebSocketConfig, WebSocketChatClient, AuthType

async def main():
    config = WebSocketConfig(
        endpoint="ws://localhost:8000/chat/ws",
        auth_type=AuthType.BEARER_TOKEN,
        token="your-token"
    )
    client = WebSocketChatClient(config)

    if await client.connect():
        await client.send_chat_message("Hello!")
        await asyncio.sleep(2)
        await client.disconnect()

asyncio.run(main())
```

### With Message Handlers

```python
def on_message(message):
    msg_type = message.get("type")
    if msg_type == "ai_response":
        print(f"Assistant: {message['message']}")
    elif msg_type == "typing":
        print("Assistant is typing...")

def on_error(error):
    print(f"Error: {error}")

def on_connected(session_id):
    print(f"Connected with session: {session_id}")

config = WebSocketConfig(
    endpoint="ws://localhost:8000/chat/ws",
    auth_type=AuthType.BEARER_TOKEN,
    token="your-token"
)

client = WebSocketChatClient(
    config,
    on_message=on_message,
    on_error=on_error,
    on_connected=on_connected
)
```

---

## WebSocket Message Protocol

### Messages You Send

**Chat message:**

```json
{ "type": "chat", "message": "Your question here" }
```

A message starting with `/<skill>` is a [slash command](skills#slash-commands): the server loads that skill
before the turn and answers with `skill_loaded`, or refuses it with `skill_error` and starts no turn. Start the
message with `//` to send a leading slash as plain text.

While a turn is running, the server keeps reading the socket: `ping` and the
`conversation_*` frames are answered straight away, so a long tool-calling turn
does not starve a client heartbeat. One turn runs per conversation: a second
`chat` into a conversation sent before that conversation's `ai_response` is
refused with an `error` frame whose `code` is `reply_in_progress` (one sent after
it is accepted, even while the server is still recording the previous turn). A
`chat` into a **different** conversation of the same connection starts its own
turn, which runs in parallel with the first. The number of running turns is
capped per user (`AUTOCHAT_MAX_PARALLEL_REPLIES_PER_USER`, default 6), however
many connections they run in (an unverified connection counts its own); a `chat`
over the limit is refused with an `error` frame whose `code` is `parallel_reply_limit`,
and is accepted again once one of the running turns has answered. Without
conversation persistence a connection has a single conversation, so it runs one
turn at a time.
A `clear` sent while a turn is running on that conversation
is refused with a `conversation_error` whose `code` is `turn_in_progress`, since
the running turn would otherwise restore the cleared history when it finishes.
If the client disconnects mid-turn, the turn still finishes and is checkpointed —
reload the conversation to see the answer.

A turn keeps running if the client opens another conversation meanwhile, so its
progress (`typing`, `tool_call_*`), `ai_response` (including the error variant),
`usage_updated` and turn `error` frames carry the turn's `conversation_id`
(`null` without conversation persistence, and on the first `typing` of a turn
that creates its conversation, which is sent again with the new id once the
conversation exists). Route each one to its conversation and ignore
those for conversations not on screen; the answer is in that conversation's
history when it is reloaded. A refusal's `error` frame names the conversation
the refused `chat` was for.

Other connections of the same user that have the conversation open (another tab
or window) follow the turn too: see
[Running turns in other tabs](conversation-persistence#running-turns-in-other-tabs).
A `chat` sent into a conversation whose turn is still running, from any of the
user's connections, is refused with an `error` frame (`code`: `reply_in_progress`),
followed by a replay of the
running turn (`turn_started` and its frames so far) so the client can follow it.

**Authenticate session:**

```json
{ "type": "auth", "auth_type": "bearer_token", "token": "your-token" }
{ "type": "auth", "auth_type": "api_key", "api_key": "key", "api_key_header": "X-API-Key" }
{ "type": "auth", "auth_type": "basic_auth", "username": "user", "password": "pass" }
{ "type": "auth", "auth_type": "oauth2", "client_id": "id", "client_secret": "secret", "token_url": "https://..." }
```

**Other commands:**

```json
{ "type": "ping" }
{ "type": "get_history" }
{ "type": "clear_history" }
{ "type": "logout" }
{ "type": "skill_catalog" }
{ "type": "model_catalog" }
{ "type": "model_catalog", "provider_id": "openai" }
```

`skill_catalog` asks for the enabled skills; the reply is a [`skill_catalog`](#skill_catalog) frame. `model_catalog`
asks for the configured providers and, with a `provider_id`, the models selectable on that provider; the reply is a
[`model_catalog`](#model_catalog) frame.

**Dynamic overrides and provider selection** (when `AUTOCHAT_ENABLE_DYNAMIC_OVERRIDES` is on):

```json
{ "type": "chat", "message": "Hi", "config_overrides": { "provider": "local" }, "override_mode": "session" }
{ "type": "config_update", "config_overrides": { "provider": "local", "model_id": "qwen3-coder" } }
{ "type": "config_reset" }
```

`override_mode` is `message` (this turn only, the default on `chat`) or `session` (kept for the next turns, the
default on `config_update`). Both answer with the applied overrides; reasons for anything not applied arrive in
`rejected_overrides` (`ai_response` metadata, or the `config_updated` frame).

A model is the pair (provider, model id). `provider` is the `id` of a configured
[LLM provider](configuration.md#llm-providers) and shares the `model_id` entry of `AUTOCHAT_ALLOWED_DYNAMIC_OVERRIDES`:

- **No `provider` or `model_id` override:** the turn runs on the default provider and its default model.
- **Only `provider`:** the turn runs on that provider's default model. Re-selecting the provider of the current
  model keeps the current model.
- **Only `model_id`:** a bare id is a model of the current provider (that of the session's model, else the
  default provider); `provider_id:model_id` names another provider explicitly.
- **Both:** a bare `model_id` is a model of `provider`.
- **Rejected:** a provider that is not configured, or whose type has no adapter (unavailable), and a model that
  belongs to another provider or is not in the provider's catalog. Both keys are then dropped with one reason, and
  the turn keeps its current model (the default one unless the session selected another).
- **Stale selection:** when a session's provider or model is no longer available (e.g. removed from the provider
  list), the turn runs on the default provider and model, the selection is dropped from the session, and
  `rejected_overrides` says so. Persisted settings are reconciled the same way on connect.

Session overrides store `model_id` as a canonical key (bare on the default provider, `provider_id:model_id`
otherwise) and keep `provider` only when the client sent it.

Switching providers mid-conversation keeps the history. When a turn runs on a provider other than the one that
wrote an earlier answer, the request is built from a sanitized copy: content is reduced to plain text
(provider-specific blocks such as Bedrock `cachePoint` or reasoning content are dropped), tool calls keep only
`name`/`args`/`id`, tool results only their id, name and output, and tool-call ids another provider would reject
(longer than 40 characters, or with other characters than letters, digits, `_` and `-`) are renamed consistently.
The stored conversation is not changed.

The secondary models of a turn follow its provider: the **fallback model** (context-window overflow) is the
fallback of the turn's provider entry and never a model of another provider; the **summarizer**
(`AUTOCHAT_SUMMARIZATION_MODEL_ID`) is used when it is a model of the turn's provider, else the turn's own model is
used. The **conversation titler** uses `AUTOCHAT_CONVERSATION_TITLE_MODEL_ID` whatever the turn's provider (so a
cheap model can title every conversation), else the turn's own model.
Admin feedback synthesis keeps using the default provider.

The chat UI's bootstrap (`GET {chat}/config`) lists what can be selected: `providers` (`[{id, label, local_inference}]`,
in configuration order, available providers only), `defaultProvider` (id) and `providerModels`
(`{provider id: [{id, name, model_family, supports_temperature, max_input_tokens, max_output_tokens}]}`, model ids as
accepted by `model_id`). No other provider detail (type, URL, region, headers, credentials) is ever sent.

A turn on a `local_inference` provider runs with the default settings: session overrides other than `provider` and
`model_id` stay stored (they apply again after switching back) but are ignored for that turn.

**Conversation management** (only when [conversation persistence](conversation-persistence) is enabled and the session is authenticated — see that page for the full protocol, auth model, and REST equivalent):

```json
{ "type": "conversation_list", "limit": 50, "offset": 0 }
{ "type": "conversation_new" }
{ "type": "conversation_load", "conversation_id": "b16d7f4e-…" }
{ "type": "conversation_delete", "conversation_id": "b16d7f4e-…" }
{ "type": "conversation_delete_all" }
{ "type": "conversation_rename", "conversation_id": "b16d7f4e-…", "title": "Renamed chat" }
```

### Messages You Receive

**Connection established:**

```json
{
  "type": "connection_established",
  "session_id": "session-abc123",
  "message": "Connected to AI assistant",
  "timestamp": "2026-01-01T10:00:00"
}
```

**AI response:**

```json
{
  "type": "ai_response",
  "message_id": "f1c2…",
  "message": "Here are the products I found...",
  "tool_calls": [...],
  "tool_results": [...],
  "timestamp": "2026-01-01T10:00:05",
  "metadata": {
    "message_id": "f1c2…",
    "model_id": "us.anthropic.claude-sonnet-5",
    "provider_id": "bedrock",
    "usage": {
      "input_tokens": 1320,
      "output_tokens": 280,
      "cache_read": 400,
      "cache_write": 0,
      "by_purpose": { "chat": { "input_tokens": 1320, "output_tokens": 280 } },
      "estimated_cost": 0.00792,
      "currency": "USD",
      "final": false
    },
    "timestamp": "2026-01-01T10:00:05",
    "tool_call_rounds": 1,
    "total_tool_calls": 2,
    "spilled_artifacts": 0,
    "preprocessing_applied": false,
    "input_tokens": 120,
    "output_tokens": 240,
    "cache_read_tokens": 0,
    "cache_write_tokens": 0,
    "stop_reason": "end_turn",
    "kb_used": true,
    "kb_chunks": 3,
    "kb_sources": [
      { "title": "Doc A", "source": "kb://a", "url": "https://…", "score": 0.91 }
    ]
  }
}
```

#### `ai_response` metadata schema

The `metadata` object carries per-turn information about the model, token usage,
tool-calling, and any knowledge-base (KB) retrieval. Keys are assembled from the
final LLM message (`message_id`, `usage`, `timestamp`) and the WebSocket handler
(everything else).

**Always present:**

| Key                     | Type                     | Description                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                       |
| ----------------------- | ------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `message_id`            | `string` (UUID)          | Stable per-turn ID, also present at the top level of the `ai_response` payload.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                   |
| `model_id`              | `string`                 | Active model ID. Written directly from server config and overwrites any value returned by the LLM.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                |
| `provider_id`           | `string`                 | Id of the provider of `model_id` (see [provider selection](#messages-you-send)).                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                  |
| `usage`                 | `object`                 | Usage of **every** AI call caused by this turn (chat rounds, retries, summarization chunks): `input_tokens`, `output_tokens`, `cache_read`, `cache_write` (subsets of `input_tokens`), `by_purpose` (`{purpose: {input_tokens, output_tokens}}` for each purpose that made a call: `chat`, `summarization`, `retry`, `title`, `embedding`), `context` (`{used_tokens, max_tokens}`: the latest chat call's prompt plus answer against the model's input window; absent when the window is unknown), `estimated_cost` (`float\|null` — `null` when any model used is unpriced), `currency` (`string\|null`) and `final`. `final: false` means a later call (conversation title) will still be added; the updated totals then arrive in a [`usage_updated`](#usage_updated) frame. Absent when no call reported usage. See [Token Usage Tracking](token-usage-tracking.md#per-turn-usage-and-cost). |
| `timestamp`             | `string` (ISO 8601)      | Timestamp of the final LLM call.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                  |
| `tool_call_rounds`      | `int` (default `0`)      | Number of tool-call loop iterations for this turn.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                |
| `total_tool_calls`      | `int` (default `0`)      | Total individual tool calls executed across all rounds.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                           |
| `spilled_artifacts`     | `int` (default `0`)      | Oversized tool results replaced by a [session artifact marker](session-artifacts.md#tool-result-markers) this turn (a replaced user message is not counted).                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                      |
| `preprocessing_applied` | `bool` (default `false`) | Whether message preprocessing ran on the user input.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                              |

**Conditional — token totals (only when the model returns usage):**

These are accumulated across all tool-call rounds of the chat model only. The
nested `usage` object above also counts summarization, retries and the title call.

| Key                  | Type  | Condition                                              | Description                                                                                                                  |
| -------------------- | ----- | ------------------------------------------------------ | ---------------------------------------------------------------------------------------------------------------------------- |
| `input_tokens`       | `int` | Present when the model returns usage                   | Total input tokens consumed across all LLM calls in this turn.                                                               |
| `output_tokens`      | `int` | Present when the model returns usage                   | Total output tokens generated across all LLM calls in this turn.                                                             |
| `cache_read_tokens`  | `int` | Present when the provider reports prompt-cache details | Input tokens read from the [prompt cache](configuration.md#prompt-caching) across all LLM calls. A subset of `input_tokens`. |
| `cache_write_tokens` | `int` | Present when the provider reports prompt-cache details | Input tokens written to the prompt cache across all LLM calls. A subset of `input_tokens`.                                   |

**Conditional — stop reason (present whenever Bedrock returns a stopReason):**

Independent of token usage — this key is forwarded whenever Bedrock reports a
`stopReason`, even if `usage` is missing. The key is omitted entirely (not sent
as `null`) when Bedrock doesn't return one.

| Key           | Type     | Condition                                     | Description                                                                                                                                                                              |
| ------------- | -------- | --------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `stop_reason` | `string` | Present whenever Bedrock returns a stopReason | Bedrock Converse's stop reason for the **final** LLM call only (`end_turn`, `max_tokens`, `tool_use`, etc.) — lets clients detect a truncated response instead of a genuinely empty one. |

**Conditional — KB results (only when the knowledge base is queried):**

| Key          | Type                   | Condition                        | Description                                                                                                 |
| ------------ | ---------------------- | -------------------------------- | ----------------------------------------------------------------------------------------------------------- |
| `kb_used`    | `bool` (always `true`) | Present only when KB was queried | Indicates the knowledge base was consulted.                                                                 |
| `kb_chunks`  | `int`                  | Present only when KB was queried | Number of KB chunks retrieved.                                                                              |
| `kb_sources` | array of `object`      | Present only when KB was queried | Each entry: `title` (`string\|null`), `source` (`string\|null`), `url` (`string\|null`), `score` (`float`). |

> **Server-side-only keys.** The graph state also tracks `fallback_model_used`
> (`bool`), `fallback_model` (`string`, present only when `fallback_model_used` is
> `true`), and `context_window_retries` (`int`). These are intentionally **not**
> forwarded in the `ai_response` payload — clients will never receive them.

#### `skill_loaded` and `skill_error`

Sent in reply to a `chat` frame holding a [slash command](skills#slash-commands). The command's turn sends no
`typing` frame before them.

```json
{ "type": "skill_loaded", "name": "job-triage", "revision": 3, "message_id": "9b1e…", "conversation_id": "b16d…", "timestamp": "2026-01-01T10:00:00" }
{ "type": "skill_error", "code": "unknown_skill", "message": "Unknown skill: 'job-triag'", "timestamp": "2026-01-01T10:00:00" }
```

- `skill_loaded`: the skill was loaded and its turn is reserved; the turn follows (`typing`, tool frames,
  `ai_response`). `revision` is the skill's stored revision; `message_id` is the id of the synthetic `load_skill`
  assistant message in history; `conversation_id` is the turn's (`null` without conversation persistence), and
  other tabs following the turn get the frame too, right after `turn_started` and before its `typing` (also when
  they join late and the turn is replayed). A conversation already answering refuses the command with an
  `error` frame instead, and no `skill_loaded` is sent.
- `skill_error`: the command was refused and **no turn runs**, so no `ai_response` follows. `code` is
  `invalid_command`, `tools_unsupported` (the selected model cannot call tools), `unknown_skill`, `skill_disabled`,
  `skills_unavailable` (no skill store, or reading it failed) or `invalid_arguments`; `message` is meant for the
  user.

#### `skill_catalog`

The reply to a `skill_catalog` request: the same `items` as
[`GET {chat_endpoint}/skills/catalog`](skills#user-catalog), read from the store on every request. It is
authorized by the socket's own session, so any credential the session authenticated with works (the HTTP route
only sees the SSO cookie or `Authorization` / `X-API-Key` headers).

```json
{ "type": "skill_catalog", "items": [{ "name": "job-triage", "display_name": "Job triage", "description": "", "parameters": [], "revision": 3 }], "timestamp": "2026-01-01T10:00:00" }
{ "type": "skill_catalog", "items": [], "error": { "code": "authentication_required", "message": "Authenticate to list skills." }, "timestamp": "2026-01-01T10:00:00" }
```

A refusal carries `error` and no items: `authentication_required` (tool auth is required and the session has not
authenticated) or `skills_unavailable` (no skill store, or reading it failed). It is never a `skill_error`, which
refuses a chat message.

#### `model_catalog`

The reply to a `model_catalog` request: every configured provider (`id`, `label`, `default`) and, when the request
named a `provider_id`, that provider's selectable models. Each model's `key` is what a `model_id` override
(`config_update`, or `/model` in the example client) accepts: `provider_id:model_id`, bare for the default provider.
The list is the provider's model catalog (for `openai`, the langchain-openai models plus the entry's `models`), narrowed
to the ids the provider serves when its startup discovery ran; it can be longer than the models the settings sidebar
offers. Only a provider's `id` and `label` are exposed.

```json
{ "type": "model_catalog", "providers": [{ "id": "bedrock", "label": "Amazon Bedrock", "default": true }, { "id": "openai", "label": "OpenAI", "default": false }], "timestamp": "2026-01-01T10:00:00" }
{ "type": "model_catalog", "providers": [], "provider_id": "openai", "models": [{ "key": "openai:gpt-4o", "id": "gpt-4o", "name": "GPT-4o", "model_family": "OpenAI", "tool_calling": true, "reasoning": false, "supports_temperature": true, "max_input_tokens": 128000, "max_output_tokens": 16384 }], "timestamp": "2026-01-01T10:00:00" }
{ "type": "model_catalog", "providers": [], "error": { "code": "unknown_provider", "message": "That provider is not configured." }, "timestamp": "2026-01-01T10:00:00" }
```

An unknown `provider_id` gets an `error` and no `models`. When tool auth is required and the socket has not
authenticated, the frame carries `error.code` `authentication_required` and no providers or models, as for
[`skill_catalog`](#skill_catalog).

#### `usage_updated`

Sent after an `ai_response` whose `metadata.usage.final` was `false`, once the
turn's remaining AI calls (currently the conversation title on the turn that
created a conversation) have finished. `message_id` matches the earlier
`ai_response.message_id`; `usage` has the same shape with `final: true` and
replaces the earlier totals. Sent whether or not a title was generated.
`conversation_id` is the turn's conversation, like on its `ai_response`.

```json
{
  "type": "usage_updated",
  "message_id": "f1c2…",
  "conversation_id": "b16d7f4e-…",
  "usage": {
    "input_tokens": 1410,
    "output_tokens": 288,
    "cache_read": 400,
    "cache_write": 0,
    "by_purpose": {
      "chat": { "input_tokens": 1320, "output_tokens": 280 },
      "title": { "input_tokens": 90, "output_tokens": 8 }
    },
    "estimated_cost": 0.00831,
    "currency": "USD",
    "final": true
  },
  "timestamp": "2026-01-01T10:00:06"
}
```

**Conversation lifecycle** (only sent when [conversation persistence](conversation-persistence) is enabled — see that page for the full protocol):

```json
{ "type": "conversation_created", "conversation_id": "b16d7f4e-…", "timestamp": "..." }
{ "type": "conversation_list", "conversations": [ { "id": "...", "title": "...", "updated_at": "...", "message_count": 3 }, { "id": "...", "title": null, "updated_at": "...", "message_count": 1 } ], "timestamp": "..." }
{ "type": "conversation_updated", "conversation": { "id": "...", "title": "", "updated_at": "...", "message_count": 2 }, "timestamp": "..." }
{ "type": "conversation_loaded", "conversation_id": "b16d7f4e-…", "conversation": { ... }, "messages": [ ... ], "in_progress": false, "live": false, "timestamp": "..." }
{ "type": "turn_started", "conversation_id": "b16d7f4e-…", "message": "What the user sent", "timestamp": "..." }
{ "type": "conversation_deleted", "conversation_id": "b16d7f4e-…", "timestamp": "..." }
{ "type": "conversation_bulk_deleted", "deleted_ids": ["b16d7f4e-…"], "active_conversation_deleted": false, "timestamp": "..." }
{ "type": "conversation_all_deleted", "deleted_count": 3, "timestamp": "..." }
{ "type": "conversation_titled", "conversation_id": "b16d7f4e-…", "title": "Configuring Okta SSO", "timestamp": "..." }
{ "type": "conversation_renamed", "conversation_id": "b16d7f4e-…", "title": "My renamed chat", "timestamp": "..." }
{ "type": "conversation_error", "code": "conversation_not_found", "message": "Conversation not found", "conversation_id": "b16d7f4e-…", "timestamp": "..." }
```

Note that `ai_response` also gains a `conversation_id` field (nullable) once
this feature is enabled — see [Conversation Persistence](conversation-persistence)
for the full lifecycle (lazy creation on first message, auto-titling, and the
`conversation_error` codes).

`conversation_list`'s `title` is `string|null`: a conversation is listed with a
`null` title from creation until the background auto-titling turn completes
(see `conversation_titled` above).

`conversation_loaded.in_progress` is `true` while a chat turn for that
conversation is still running on the server (e.g. you reconnected mid
tool-loop), including on another worker if its last checkpoint is recent.
Use it, not the shape of `messages`, to decide whether to show a
"still working" state and re-poll with `conversation_load` — see
[Interrupted turns](conversation-persistence#in-progress-and-interrupted-turns).
When `live` is `true` the turn's frames follow on this socket, so there is
nothing to poll for.

`conversation_bulk_deleted` has `from_other_connection: true` when another of the
user's connections made the delete; the reply to this connection's own
`conversation_delete_bulk` does not have the field.

**Typing indicator:**

```json
{ "type": "typing", "message": "AI is thinking...", "conversation_id": "b16d7f4e-…", "timestamp": "..." }
{ "type": "typing", "message": "Calling get_jobs... (1/1)", "conversation_id": "b16d7f4e-…", "timestamp": "..." }
```

While the model streams its answer, `typing` frames carry the **whole text so far** (each replaces the previous one),
not just the new words. A client that wants a streaming effect prints the part after what it already showed (the
[example client](https://github.com/gabrielbriones/auto-bedrock-chat-fastapi/blob/main/examples/websockets/interactive.py)
does); the final `ai_response` repeats the complete message.

**Tool call progress:** sent alongside the `typing` notices above, one frame as each
tool call starts and one as it finishes (calls in a round run concurrently, so ends
can arrive in any order). Lets a client list each call live with its status.
Outputs are not repeated here; they arrive with `ai_response.tool_results`.

```json
{ "type": "tool_call_start", "tool_call_id": "tooluse_8f2c1a", "name": "get_jobs", "arguments": { "status": "running" }, "position": 1, "total": 2, "conversation_id": "b16d7f4e-…", "timestamp": "..." }
{ "type": "tool_call_end", "tool_call_id": "tooluse_8f2c1a", "name": "get_jobs", "status": "success", "error": null, "duration_ms": 184, "conversation_id": "b16d7f4e-…", "timestamp": "..." }
```

`status` is `"error"` (with `error` set) for a failed call, an unknown tool, missing
required arguments, or a call skipped by `max_tool_calls`.

**Auth response:**

```json
{ "type": "auth_response", "success": true, "message": "Authentication successful" }
```

**Error:**

```json
{ "type": "error", "message": "Error description" }
{ "type": "error", "code": "parallel_reply_limit", "message": "You already have 6 replies running. Wait for one to finish before starting another.", "conversation_id": "b16d7f4e-…", "timestamp": "..." }
```

`code` is present on a refused `chat` (`reply_in_progress`, `parallel_reply_limit`, `invalid_message`); the
refused message started no turn, and any turn already running is unaffected. `conversation_id`, when present,
names the conversation the error belongs to; a turn's `error` without a `code` means that turn has ended.

---

## Connection Options

| Option   | Default                       | Description                                               |
| -------- | ----------------------------- | --------------------------------------------------------- |
| `--url`  | `ws://localhost:8000/chat/ws` | WebSocket endpoint                                        |
| `--auth` | `none`                        | Auth type: `none`, `bearer`, `api_key`, `basic`, `oauth2` |
| `--demo` | `false`                       | Run demo mode (non-interactive)                           |

---

## Environment Variables

```bash
export AUTOCHAT_WS_ENDPOINT="ws://localhost:8000/chat/ws"
export AUTOCHAT_AUTH_TYPE="bearer_token"
export AUTOCHAT_AUTH_TOKEN="your-token"
```

---

## See Also

- [Authentication](authentication.md) — auth types and credential flow
- [Chat UI](chat-ui.md) — built-in web interface
- [Conversation Persistence](conversation-persistence.md) — per-user named conversations, sidebar, REST API
- `examples/websockets/interactive.py` — full source code
