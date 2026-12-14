# autolangchat

🤖 **Automatically add AI chat capabilities to your FastAPI application with Amazon Bedrock integration**

Transform any FastAPI app into an intelligent AI assistant. The plugin reads your OpenAPI spec, generates AI-callable tools from your endpoints, and provides a real-time WebSocket chat interface powered by Amazon Bedrock — all with a single integration call.

This repository is still named `auto-bedrock-chat-fastapi`, but the actively developed runtime package is `autolangchat`.

[![PyPI version](https://badge.fury.io/py/auto-bedrock-chat-fastapi.svg)](https://badge.fury.io/py/auto-bedrock-chat-fastapi)
[![Python 3.10+](https://img.shields.io/badge/python-3.10+-blue.svg)](https://www.python.org/downloads/)

---

## ✨ Key Features

- **Zero-config tool generation** — OpenAPI spec → AI tools automatically
- **Framework-agnostic** — works with Express.js, Flask, Django, or any framework via an OpenAPI spec file
- **Real-time WebSocket chat** with a built-in web UI
- **Amazon Bedrock** support for Claude, GPT OSS, Llama, Titan, and other models
- **5 authentication methods** for securing AI tool calls (Bearer, Basic, API Key, OAuth2, Custom)
- **RAG support** — web crawler, vector DB, and embedding pipeline for knowledge-base-grounded responses
- **Smart token management** — automatic truncation and optional AI summarization to prevent context overflow

---

## 🚀 Quick Start

### Install

```bash
pip install git+https://github.com/gabrielbriones/auto-bedrock-chat-fastapi.git
```

### Add to Your App

```python
from fastapi import FastAPI
from autolangchat import add_autolangchat

app = FastAPI(title="My API")

@app.get("/products")
async def list_products():
    return [{"id": 1, "name": "Widget", "price": 9.99}]

# One line adds AI chat + WebSocket + built-in UI
add_autolangchat(app, allowed_paths=["/products"])
```

### Configure an LLM provider (`.env`)

Declare the providers the app may use (here Amazon Bedrock with your ambient AWS credentials: IAM role,
AWS CLI profile or the standard AWS environment variables). The app does not start without one:

```bash
AUTOCHAT_PROVIDERS='[{"id":"bedrock","type":"bedrock","label":"Amazon Bedrock","region":"us-east-1","default_model":"us.anthropic.claude-sonnet-5"}]'
# or point to a YAML/JSON file with several providers: AUTOCHAT_PROVIDERS_FILE=providers.yaml
```

See the [configuration guide](docs/wiki/configuration.md#llm-providers) for the provider file format, `credential_ref`
secrets, [OpenAI-compatible endpoints](docs/wiki/openai-compatible-gateway.md) (internal gateways, vLLM, LiteLLM; `pip install autolangchat[openai]`), and how to migrate from the removed `AWS_*` / `AUTOCHAT_MODEL_ID` variables.

### Run

The chat UI is a React SPA under [`frontend/`](frontend/README.md). Build it once before
running the backend (the `Dockerfile` does this for you for a container build):

```bash
cd frontend && npm ci && npm run build && cd ..
uvicorn app:app --reload
```

Open `http://localhost:8000/chat/ui` and start chatting with your API. Skipping the build
step leaves `/chat/ui` returning a 503 placeholder ("SPA build not found") — the rest of the
plugin (WebSocket, tool calls) still works without it.

Point `AUTOCHAT_UI_DIST_DIR` at the build if it lives elsewhere. Released wheels
(`.github/workflows/release.yml`) ship the built SPA inside the package, so installing from a
release wheel needs no Node toolchain and no build step.

Iterating on the frontend's own source instead of just using the built-in UI? Run
`npm run dev` in `frontend/` (defaults to port 3000) alongside the backend instead of
building — see [`frontend/README.md`](frontend/README.md#develop) for the dev-server workflow.

### Using a Custom `lifespan`

`autolangchat` does not use FastAPI's deprecated `@app.on_event("startup")` /
`@app.on_event("shutdown")` hooks — per the
[ASGI lifespan spec](https://asgi.readthedocs.io/en/latest/specs/lifespan.html)
and [FastAPI's lifespan docs](https://fastapi.tiangolo.com/advanced/events/),
those hooks are silently skipped by FastAPI whenever the app defines its own
`lifespan` context manager, so relying on them is fragile. Instead, the
plugin exposes public `startup()` / `shutdown()` methods that **must** be
called explicitly from your app's `lifespan`:

```python
from contextlib import asynccontextmanager

from fastapi import FastAPI
from autolangchat import add_autolangchat

@asynccontextmanager
async def lifespan(app: FastAPI):
    plugin = getattr(app.state, "autolangchat_plugin", None)
    if plugin is not None:
        await plugin.startup()
    yield
    if plugin is not None:
        await plugin.shutdown()

app = FastAPI(title="My API", lifespan=lifespan)
app.state.autolangchat_plugin = add_autolangchat(app, allowed_paths=["/products"])
```

`plugin.startup()`:

1. Opens the LangGraph checkpointer connection pool and initialises the schema.
2. Schedules the background checkpoint-expiry sweep task.
3. Auto-populates the knowledge base (if configured).
4. Opens the feedback-store connection pool.
5. Schedules the KB credibility-decay background task (if enabled).

`plugin.shutdown()` tears down the same resources in reverse. Both methods
are idempotent — safe to call multiple times (e.g. `startup()` called twice
in a row is a no-op the second time), and `shutdown()` is a no-op if
`startup()` was never called.

If you use `create_fastapi_with_autolangchat()` instead of manually creating
the `FastAPI` app, this wiring is already done for you — its built-in
`lifespan` calls `plugin.startup()` / `plugin.shutdown()` automatically.

---

## 🏗️ Architecture

```mermaid
graph TD
    App["Your FastAPI App"]
    Plugin["add_autolangchat(app)"]
    WS["WebSocket Handler (/chat/ws)\nsession auth · checkpoint restore · message routing"]
    Graph["LangGraph StateGraph\nautolangchat/graph/"]
    RAGNode["rag node\noptional KB retrieval + system prompt injection"]
    Pre["preprocess node\ntoken budget — truncation / AI summarization"]
    LLM["llm node\nChatBedrockConverse (.astream() + fallback)"]
    ToolsNode["tools node\nOpenAPI-backed tool execution loop"]
    TM["Tool Manager\nOpenAPI spec → AI tools → HTTP calls to your API"]
    RAGStack["Optional RAG Stack"]
    Crawler["ContentCrawler\nweb + local file ingestion"]
    Embed["EmbeddingPipeline\nBedrock Titan embeddings"]
    VDB["VectorDB\nSQLite-vec semantic search"]

    App --> Plugin
    Plugin --> WS
    Plugin --> Graph
    Plugin --> TM
    Plugin --> RAGStack

    Graph --> RAGNode
    Graph --> Pre
    Graph --> LLM
    Graph --> ToolsNode

    RAGStack --> Crawler
    RAGStack --> Embed
    RAGStack --> VDB
```

**Request flow:**

```mermaid
flowchart LR
    U["User Message"]
    CR["Checkpoint\nRestore"]
    RAG["RAG Retrieval\n(optional)"]
    PP["Preprocess\ntoken budget"]
    CBC["ChatBedrockConverse\nstreaming"]
    TC["Tool Calls\n(as needed)"]
    Resp["Final Response\nvia WebSocket"]

    U --> CR --> RAG --> PP --> CBC --> TC --> CBC --> Resp
```

**Checkpointing:** Conversation state is persisted via LangGraph `MemorySaver` or `AsyncPostgresSaver`, keyed by `session_id`.

---

## 📁 Source Code Structure

```
autolangchat/
├── plugin.py                        # Entry point: add_autolangchat(), create_fastapi_with_autolangchat()
├── app.py                           # Standalone app factory
├── config.py                        # ChatConfig — all settings via Pydantic + .env (AUTOCHAT_* vars)
├── defaults.py                      # Centralized default values (thresholds, timeouts, ratios)
├── exceptions.py                    # Custom exception types
├── models.py                        # Pydantic request/response models
├── websocket_handler.py             # WebSocket lifecycle; delegates to LangGraph graph
├── auth_handler.py                  # Authentication types and credential management
├── session_manager.py               # In-memory session lifecycle
├── message_preprocessor.py         # Two-stage token budget pipeline
├── kb_credibility.py                # KB source credibility scoring
├── graph/
│   ├── graph.py                     # build_chat_graph(config, tool_manager) → CompiledGraph
│   ├── state.py                     # ChatState(TypedDict)
│   ├── routing.py                   # should_continue() edge function
│   ├── checkpointer.py              # MemorySaver / AsyncPostgresSaver
│   ├── nodes/
│   │   ├── init_turn.py             # Turn initialization node
│   │   ├── rag.py                   # Optional KB retrieval + enhanced system prompt injection
│   │   ├── preprocess.py            # Wraps MessagePreprocessor — token budget stages
│   │   ├── llm_call.py              # ChatBedrockConverse node (.astream() + fallback model)
│   │   ├── citation_boost.py        # Citation relevance boosting
│   │   └── token_usage.py           # Per-turn token-usage recording (optional, post-turn)
│   └── tools/
│       ├── generator.py             # OpenAPI spec → tool schema generation
│       ├── manager.py               # Tool registry + LangChain tool execution
│       └── tool_node.py             # Tool-call execution node
├── admin/
│   ├── admin_auth.py                # Admin authentication
│   ├── admin_errors.py              # Admin error handlers
│   ├── admin_feedback_routes.py     # Feedback admin routes
│   ├── admin_kb_routes.py           # Knowledge base admin routes
│   ├── admin_synthesis_routes.py    # Synthesis admin routes
│   └── synthesizer.py               # Feedback synthesis logic
├── commands/
│   └── kb.py                        # KB CLI commands
├── sso/
│   ├── sso_handler.py               # SSO handlers (Azure AD, Okta)
│   └── sso_session_store.py         # SSO session storage
├── rag/
│   ├── content_crawler.py           # Web + local file ingestion
│   ├── embedding_pipeline.py        # Embedding ingestion pipeline
│   └── bedrock_embeddings.py        # Bedrock Titan embeddings client
├── db/
│   ├── feedback_base.py             # Abstract feedback store
│   ├── feedback_sqlite.py           # SQLite feedback store
│   ├── feedback_postgres.py         # Postgres feedback store
│   ├── kb_base.py                   # Abstract KB store
│   ├── kb_sqlite.py                 # SQLite KB store
│   ├── kb_postgres.py               # Postgres KB store
│   └── sql/                         # SQL schema files
└── spa.py                           # Serves the React SPA build at ui_endpoint with fallback routing
frontend/                            # React + Vite SPA sources (built into frontend/dist)
```

---

## 📖 Documentation

Full documentation is in [`docs/wiki/`](docs/wiki/):

| Topic                        | Page                                                       |
| ---------------------------- | ---------------------------------------------------------- |
| System architecture          | [architecture.md](docs/wiki/architecture.md)               |
| All configuration settings   | [configuration.md](docs/wiki/configuration.md)             |
| FastAPI plugin integration   | [fastapi-plugin.md](docs/wiki/fastapi-plugin.md)           |
| OpenAPI / framework-agnostic | [openapi-integration.md](docs/wiki/openapi-integration.md) |
| Tool calling & generation    | [tool-calling.md](docs/wiki/tool-calling.md)               |
| Built-in Chat UI             | [chat-ui.md](docs/wiki/chat-ui.md)                         |
| WebSocket client script      | [websocket-client.md](docs/wiki/websocket-client.md)       |
| Authentication methods       | [authentication.md](docs/wiki/authentication.md)           |
| Single Sign-On               | [sso.md](docs/wiki/sso.md)                                 |
| RAG (crawler + vector DB)    | [rag-feature.md](docs/wiki/rag-feature.md)                 |
| Feedback collection          | [feedback-collection.md](docs/wiki/feedback-collection.md) |
| Admin API                    | [admin-api.md](docs/wiki/admin-api.md)                     |
| Feedback synthesis           | [feedback-synthesis.md](docs/wiki/feedback-synthesis.md)   |
| Token management             | [token-management.md](docs/wiki/token-management.md)       |
| CI pipelines                 | [ci-pipelines.md](docs/wiki/ci-pipelines.md)               |
| CD / deployment              | [cd-pipelines.md](docs/wiki/cd-pipelines.md)               |

---

## Dependency Management

The canonical source of truth for dependencies is [`pyproject.toml`](pyproject.toml), managed via [Poetry](https://python-poetry.org/).

[`requirements.txt`](requirements.txt) is a pip-compatible export derived from `poetry.lock`. It is used by CI pipelines and consumers (e.g. other repositories that install this package via pip). **Do not edit `requirements.txt` manually.**

After adding, removing, or updating any dependency in `pyproject.toml`, regenerate `requirements.txt`:

```bash
poetry export -f requirements.txt --without-hashes --output requirements.txt
```

A CI check in the `Code Quality` workflow will fail if `requirements.txt` is out of sync with `poetry.lock`.

---

## 🔧 Requirements

- Python >=3.10, <4.0
- FastAPI 0.100+
- AWS account with Bedrock access enabled
