# Connecting an internal LLM gateway

This guide connects autolangchat to an OpenAI-compatible backend such as an internal LLM gateway, vLLM, LiteLLM or
Ollama, in addition to (or instead of) Amazon Bedrock. The full option reference is in
[Configuration](configuration#openai-compatible-providers); the design is in [Architecture](architecture#the-openai-adapter).

## 1. Install the optional dependency

```bash
pip install autolangchat[openai]
```

The app refuses to start when a provider of type `openai` or `openai_compatible` is configured without it, and the
error says how to install it.

## 2. Provide the API key

Secrets never go in the provider file. Put the key in the process environment (or the `.env` file in the working
directory) and refer to it with `credential_ref`:

```bash
export GATEWAY_API_KEY=...   # sent as "Authorization: Bearer ..."
```

A backend that needs no key can use `credential_ref: ambient` (the default); a placeholder is sent because the SDK
insists on one. The key, bearer tokens and the proxy URL are removed from errors, logs and `/chat/health`.

## 3. Declare the provider and its models

Create `providers.yaml` and point `AUTOCHAT_PROVIDERS_FILE` at it (or put the same list in `AUTOCHAT_PROVIDERS` as
JSON). A gateway usually serves models autolangchat has no built-in knowledge of, so declare them with their limits:

```yaml
- id: gateway # immutable slug: it is stored with user settings, usage rows and conversations
  type: openai_compatible
  label: Internal gateway # shown to users
  default: true
  base_url: https://llm-gateway.example.com/v1
  credential_ref: env:GATEWAY_API_KEY
  default_model: llama-3.3-70b
  fallback_model: llama-3.3-70b-long
  models:
    - id: llama-3.3-70b
      name: Llama 3.3 70B
      family: meta
      max_input_tokens: 131072 # the context window
      max_output_tokens: 8192
      supports_top_p: false
    - id: llama-3.3-70b-long
      max_input_tokens: 1000000
```

```bash
export AUTOCHAT_PROVIDERS_FILE=providers.yaml
```

What the limits do: truncation, AI summarization and artifact (spill) thresholds are derived from `max_input_tokens`;
`max_tokens` is clamped to `max_output_tokens`; `supports_temperature` / `supports_top_p` / `tool_calling` decide what is
sent. A model you do not declare still works with conservative defaults (a 16k context window, no output cap), and
startup logs a warning naming it. Once `models` is non-empty, `default_model`, `fallback_model` and `available_models`
must be among the declared ids.

The `fallback_model` is what a context-window overflow falls back to, after one emergency re-truncation of the same
model. It must be a model of the same provider.

## 4. Reach the gateway

| Situation                         | Entry options                                                                                              |
| --------------------------------- | ---------------------------------------------------------------------------------------------------------- |
| Private CA                        | environment: `REQUESTS_CA_BUNDLE=/path/to/ca.pem` (honored by the adapter; `SSL_CERT_FILE` also works)     |
| Self-signed test gateway          | `verify_ssl: false` (not for production)                                                                   |
| Corporate proxy                   | `proxy: http://proxy.example.com:3128` (no credentials in the URL; `NO_PROXY` exempts the gateway host)    |
| Extra headers (team, tenant, ...) | `headers: { X-Team: platform }` (a value like `env:VAR` is read from the environment: never paste secrets) |
| Slow models                       | `timeout: 300` seconds, `max_retries: 2`                                                                   |

Without `proxy`, the standard `HTTPS_PROXY` / `NO_PROXY` environment variables apply as usual.

## 5. Optionally filter models by what the gateway serves

With `discovery: true` the app calls `GET {base_url}/models` once at startup and offers only the declared models the
gateway lists (ids only). If the call fails, or lists none of your models, the declared list is used unchanged.

## 6. Verify

```bash
curl -s http://localhost:8000/chat/health
```

`llm.status` is `healthy` when the default model answered a minimal request. Otherwise `llm.error` names the provider
and model and the cause (for example a connection failure or a rejected key) without the key.

Then chat with the default model in the UI. Token usage appears in the usage summary; the cost is always `null` for an
`openai_compatible` provider (it is never priced, and `pricing` in `models` is rejected).

## Troubleshooting

| Symptom                                                                | Cause and fix                                                                                                                                                                                                                                                              |
| ---------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Startup: `needs the optional langchain-openai package`                 | `pip install autolangchat[openai]`                                                                                                                                                                                                                                         |
| Startup: `... is not declared in the models list of its provider`      | `default_model`, `fallback_model` or `available_models` names a model missing from `models`                                                                                                                                                                                |
| Startup: `credential_ref ... unset or empty`                           | The variable is not in the environment or the `.env` file                                                                                                                                                                                                                  |
| `/chat/health` unhealthy: connection error                             | Wrong `base_url`, firewall, or a proxy that is needed (`proxy:`) or not (`NO_PROXY`)                                                                                                                                                                                       |
| `CERTIFICATE_VERIFY_FAILED` (`unable to get local issuer certificate`) | The gateway's CA is not trusted: set `REQUESTS_CA_BUNDLE` (or `SSL_CERT_FILE`) to the CA file in the environment that starts the app, inside a container too (mount the file). If it still fails, a proxy is re-signing the connection: add the gateway host to `NO_PROXY` |
| `/chat/health` unhealthy: 401                                          | The key is wrong, or the gateway expects it in its own header: add `headers: { api-key: 'env:GATEWAY_API_KEY' }` (the bearer token is still sent too)                                                                                                                      |
| Requests rejected for `max_completion_tokens`                          | The backend only knows `max_tokens`; the adapter sends `max_completion_tokens`, which current vLLM, LiteLLM and Ollama accept                                                                                                                                              |
| Usage and cost are empty                                               | The backend does not report usage on streamed responses; usage is then unknown and the cost `null`                                                                                                                                                                         |
| Context overflow is not recovered                                      | The backend's error wording is not recognized; it must mention `context_length_exceeded`, "maximum context length" or similar                                                                                                                                              |
| A model works but is truncated very early                              | It is undeclared and uses the 16k default window; declare it with its real `max_input_tokens`                                                                                                                                                                              |

## Limits

- Embeddings (`KB_EMBEDDING_MODEL`) are Bedrock-only; keep a Bedrock provider in the list for a knowledge base.
- There is no prompt caching (`cachePoint`) for these providers.
- HTTP redirects are not followed: a header such as `api-key` would travel to the redirect target. Point `base_url` at the final URL.
- Startup does not contact the gateway (apart from the optional discovery); an unreachable gateway shows up at call
  time and in `/chat/health`.
