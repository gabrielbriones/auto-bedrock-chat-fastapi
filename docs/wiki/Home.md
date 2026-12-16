# autolangchat Wiki

Welcome to the **autolangchat** documentation wiki. This library lets you add AI chat capabilities powered by Amazon Bedrock to any FastAPI application — or any framework via an OpenAPI spec — with minimal setup.

The repository name is still `auto-bedrock-chat-fastapi`, but the actively developed Python package and public API are `autolangchat` and `add_autolangchat(...)`.

---

## 📚 Wiki Pages

| Page                                                   | Description                                                                                                               |
| ------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------- |
| [Architecture](architecture)                           | System components, data flow, and module overview                                                                         |
| [Configuration](configuration)                         | All settings, `.env` reference, code overrides                                                                            |
| [OpenAI-compatible Gateway](openai-compatible-gateway) | Connect an internal LLM gateway, vLLM, LiteLLM or OpenAI: provider entry, model catalog, TLS/proxy, troubleshooting       |
| [FastAPI Plugin Integration](fastapi-plugin)           | How to add the plugin to a FastAPI app, with examples                                                                     |
| [OpenAPI Integration](openapi-integration)             | Framework-agnostic usage via OpenAPI specs (Express.js, Flask, etc.)                                                      |
| [Tool Calling](tool-calling)                           | How tools are generated from OpenAPI specs and called by the AI                                                           |
| [Chat UI](chat-ui)                                     | Built-in web chat interface, endpoints, and UI customization                                                              |
| [Preset Prompts](preset-prompts)                       | One-click prompt buttons, YAML format, `{{JOB_ID}}` placeholder                                                           |
| [Skills](skills)                                       | Admin-managed instruction sets: model, limits, admin REST API, user catalog                                               |
| [WebSocket Client](websocket-client)                   | Python WebSocket client script, connection options, auth examples                                                         |
| [Authentication](authentication)                       | All auth methods, credential flow, and verification endpoint                                                              |
| [SSO (Single Sign-On)](sso)                            | OAuth2/OIDC SSO integration, provider examples, and troubleshooting                                                       |
| [RAG Feature](rag-feature)                             | Web crawler, vector DB, embedding pipeline, hybrid search                                                                 |
| [Token Management](token-management)                   | Input token limits, AI summarization, text truncation                                                                     |
| [Token Usage Tracking](token-usage-tracking)           | Per-turn token counts, `TokenUsageStore` backends, config reference                                                       |
| [Feedback Collection](feedback-collection)             | 👍 / 👎 ratings, corrections, FeedbackStore backends                                                                      |
| [Admin API](admin-api)                                 | Reviewer HTTP surface for feedback + KB management                                                                        |
| [Feedback Synthesis](feedback-synthesis)               | Synthesizing approved feedback into KB articles via LLM                                                                   |
| [Conversation Persistence](conversation-persistence)   | Per-user named conversations, sidebar UI, WebSocket protocol, REST API                                                    |
| [Continuous Learning Loop](continuous-learning-loop)   | Architecture, config, reviewer guide, effectiveness tracking, and troubleshooting for the feedback → synthesis → RAG loop |
| [CI Pipelines](ci-pipelines)                           | GitHub Actions for tests, linting, and code quality                                                                       |
| [CD Pipelines](cd-pipelines)                           | GitHub Actions for builds, Docker, staging, and production                                                                |

---

## 🚀 Quick Navigation

**New to the project?** Start with [Architecture](architecture), then [FastAPI Plugin Integration](fastapi-plugin).

**Adding preset prompt buttons to the UI?** See [Preset Prompts](preset-prompts).

**Managing admin-defined skills at runtime?** See [Skills](skills).

**Configuring the plugin?** See [Configuration](configuration).

**Using an internal LLM gateway, vLLM or LiteLLM instead of (or next to) Bedrock?** See [OpenAI-compatible Gateway](openai-compatible-gateway).

**Adding authentication?** See [Authentication](authentication) for manual auth methods, or [SSO](sso) for Single Sign-On.

**Working with AI knowledge bases?** See [RAG Feature](rag-feature).

**Synthesizing approved feedback into KB articles?** See [Feedback Synthesis](feedback-synthesis).

**Want per-user named conversation history and a sidebar UI?** See [Conversation Persistence](conversation-persistence).

**Operating the full learning loop (reviewer guide, credibility decay, troubleshooting)?** See [Continuous Learning Loop](continuous-learning-loop).

**Running in CI/CD?** See [CI Pipelines](ci-pipelines) and [CD Pipelines](cd-pipelines).
