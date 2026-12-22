# Configuration

All plugin settings are managed through `ChatConfig` (a Pydantic `BaseSettings` model). Values can be set via `.env` file, environment variables, or passed directly in code.

---

## Quick Start

1. Copy the example env file and edit it:

```bash
cp .env.example .env
```

1. In your app, most settings load automatically from `.env`. List-type fields must be set in code:

```python
from fastapi import FastAPI
from autolangchat import add_autolangchat

app = FastAPI()

autolangchat_plugin = add_autolangchat(
    app,
    allowed_paths=["/api/products", "/api/users"],   # must be in code
    excluded_paths=["/docs", "/admin"]               # must be in code
)
```

> **Why code for lists?** Pydantic v2 does not support list parsing from `.env` files.

---

## Full Configuration Reference

### LLM providers

The administrator declares a **list of providers**; the provider list is the only source of provider
configuration. There is no implicit provider: the app refuses to start without at least one entry.

| Env Variable              | Description                                                                                                 |
| ------------------------- | ----------------------------------------------------------------------------------------------------------- |
| `AUTOCHAT_PROVIDERS_FILE` | Path to a YAML or JSON file with the provider list (a relative path resolves against the working directory) |
| `AUTOCHAT_PROVIDERS`      | The same list as inline JSON                                                                                |

Set exactly one of them; setting both is a startup error. Both are read from the process environment first and then
from the `.env` file in the working directory (the default file `ChatConfig` reads; a custom `ChatConfig(_env_file=...)`
does not carry provider settings, so put them in the process environment or that default file). The list is loaded once
at startup (so `env:` credentials are read then, not per request); it is only re-read if the settings or the provider
file change.

```yaml
# providers.yaml
- id: bedrock # unique, immutable slug [a-z0-9][a-z0-9_-]*; stored with user settings, usage rows, conversations
  type: bedrock
  label: Amazon Bedrock # the only provider information the UI receives
  default: true # optional; the default provider is the entry with default: true, else the first
  region: us-east-1
  credential_ref: ambient # default: AWS credential chain / IAM role, no static keys
  default_model: us.anthropic.claude-sonnet-5
  fallback_model: us.anthropic.claude-haiku-4-5-20251001-v1:0
  available_models: [us.anthropic.claude-sonnet-5, us.anthropic.claude-haiku-4-5-20251001-v1:0]
  default_region: global # inference-profile prefix applied to bare model ids
- id: local
  type: openai_compatible # needs `pip install autolangchat[openai]`
  label: Local vLLM
  base_url: http://vllm.internal:8000/v1
  credential_ref: env:VLLM_API_KEY
  default_model: llama-3.3-70b
  models: # the model catalog is declared inline; see "OpenAI-compatible providers" below
    - id: llama-3.3-70b
      max_input_tokens: 131072
      max_output_tokens: 8192
```

| Field                                                             | Types                         | Required        | Description                                                                                                                                                                                                                                    |
| ----------------------------------------------------------------- | ----------------------------- | --------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `id`                                                              | all                           | yes             | Unique slug. Never rename it: it is persisted, so renaming orphans data                                                                                                                                                                        |
| `type`                                                            | all                           | yes             | `bedrock`, `openai` or `openai_compatible`                                                                                                                                                                                                     |
| `label`                                                           | all                           | no              | Name shown to users (defaults to `id`)                                                                                                                                                                                                         |
| `default`                                                         | all                           | no              | At most one entry may set `true`                                                                                                                                                                                                               |
| `credential_ref`                                                  | all                           | no              | `ambient` (default) or `env:<VAR_NAME>`; see below                                                                                                                                                                                             |
| `default_model`                                                   | all                           | yes             | Model used by default (replaces `AUTOCHAT_MODEL_ID`)                                                                                                                                                                                           |
| `fallback_model`                                                  | all                           | no              | Model retried when the primary fails (replaces `AUTOCHAT_FALLBACK_MODEL`)                                                                                                                                                                      |
| `available_models`                                                | all                           | no              | Models offered in the settings sidebar (replaces `AUTOCHAT_AVAILABLE_MODELS`); empty = the provider's full catalog                                                                                                                             |
| `local_inference`                                                 | all                           | no              | `true` for a provider running on our own hardware (default `false`): the chat UI shows no cost for its answers and its models always run with the default settings (session overrides other than the model are ignored on its turns)          |
| `embedding_models`                                                | all                           | no              | Embedding models of the provider and their settings (dimensions, batch size, prefixes); see [Embedding models](#embedding-models)                                                                                                              |
| `region`                                                          | `bedrock`                     | yes             | AWS region of the Bedrock endpoint (replaces `AWS_REGION`)                                                                                                                                                                                     |
| `default_region`                                                  | `bedrock`                     | no              | Inference-profile prefix (`us`, `eu`, `au`, `jp`, `global`) applied to bare model ids (replaces `AUTOCHAT_DEFAULT_REGION`)                                                                                                                     |
| `aws_access_key_id`, `aws_secret_access_key`, `aws_session_token` | `bedrock`                     | no              | `env:<VAR>` references (never the keys themselves) to AWS keys held in variables not named `AWS_*`; the key and secret go together, the token is optional                                                                                      |
| `discovery`                                                       | all                           | no              | Ask the provider at startup which model ids it serves and offer only those. Default `true` for `bedrock` (which also needs `AUTOCHAT_MODEL_DISCOVERY_ENABLED`), `false` for `openai` / `openai_compatible`                                     |
| `base_url`                                                        | `openai_compatible`, `openai` | compatible: yes | `http(s)` endpoint; optional for `openai` (defaults to the OpenAI API)                                                                                                                                                                         |
| `headers`                                                         | `openai_compatible`           | no              | Extra request headers. A value written `env:<VAR>` is read from the environment at startup (use it for a key a gateway wants in its own header, e.g. `api-key: env:GATEWAY_API_KEY`); other values are sent as written, so never paste secrets |
| `verify_ssl`                                                      | `openai_compatible`           | no              | `false` skips TLS verification (not recommended). Which CAs are trusted is the environment's: see [TLS trust](#tls-trust)                                                                                                                      |
| `proxy`                                                           | `openai`, `openai_compatible` | no              | `http(s)` proxy URL without credentials; `NO_PROXY` exempts the gateway host                                                                                                                                                                   |
| `organization`                                                    | `openai`                      | no              | OpenAI organization id, sent with every request                                                                                                                                                                                                |
| `timeout`, `max_retries`                                          | `openai`, `openai_compatible` | no              | Request timeout in seconds (overrides the generation read timeout) and SDK retry count                                                                                                                                                         |
| `models`                                                          | `openai`, `openai_compatible` | no              | `openai_compatible`: the model catalog. `openai`: additions to and overrides of the packaged catalog. A list of [model profiles](#model-profiles) (see below)                                                                                  |

Unknown fields are rejected. Every entry's `default_model`, `fallback_model` and `available_models` are checked against
the catalog of the provider each model belongs to (for Bedrock, the langchain-aws profile table; for `openai`, the
langchain-openai profile table plus the entry's `models`; for `openai_compatible`, the entry's own `models` list) at
startup, not only the default entry's. A model id that is not in its catalog is rejected, so a typo fails at startup. A `fallback_model` must be a model of the
entry's own provider. An entry whose type has no registered adapter is **unavailable**: startup logs a warning, the
other providers keep working, and choosing one of its models fails with a clear message.

#### OpenAI-compatible providers

`openai_compatible` (internal gateways, vLLM, LiteLLM, Ollama, ...) and `openai` (api.openai.com) use one adapter built
on `langchain-openai`'s `ChatOpenAI`. They differ in configuration and in where the model catalog comes from:
`openai_compatible` requires `base_url` and declares its own models, `openai` defaults `base_url` to
`https://api.openai.com/v1` and has a [built-in catalog](#openai-provider). Install the optional extra; startup fails with an install hint when an entry
of either type is configured without it:

```bash
pip install autolangchat[openai]
```

A complete entry (see also the [gateway guide](openai-compatible-gateway)):

```yaml
- id: gateway
  type: openai_compatible
  label: Internal gateway
  base_url: https://llm-gateway.example.com/v1
  credential_ref: env:GATEWAY_API_KEY # sent as the bearer token; `ambient` sends a placeholder for backends that need none
  headers: { X-Team: platform, api-key: "env:GATEWAY_API_KEY" } # extra headers; env: values are secrets read at startup
  proxy: http://proxy.example.com:3128
  timeout: 120
  max_retries: 2
  discovery: true # GET {base_url}/models once at startup; failure keeps the declared list
  default_model: llama-3.3-70b
  fallback_model: llama-3.3-70b-long # tried when the context window overflows
  available_models: [llama-3.3-70b, llama-3.3-70b-long] # default: every declared model
  models:
    - id: llama-3.3-70b
      name: Llama 3.3 70B
      family: meta # picks the chars/token ratios and the picker group
      max_input_tokens: 131072 # the context window: truncation, summarization and artifact limits derive from it
      max_output_tokens: 8192 # max_tokens is clamped to it
      supports_top_p: false # parameters the model rejects are dropped from the request
    - id: llama-3.3-70b-long
      max_input_tokens: 1000000
```

How these providers behave:

- **Model catalog.** For `openai_compatible`, models are declared inline with the [profile fields](#model-profiles)
  (`prompt_caching` must stay `false`). When `models` is non-empty, `default_model`, `fallback_model` and
  `available_models` must all be declared in it. Without `models`, any model id works with the conservative default
  profile and startup logs a warning naming each undeclared model. `openai` has a built-in catalog: see
  [OpenAI provider](#openai-provider).
- **Requests.** Sampling parameters the profile says the model rejects are dropped and `max_tokens` is clamped to
  `max_output_tokens` (sent as `max_completion_tokens`, which current vLLM, LiteLLM and Ollama accept). Streaming asks for
  usage (`stream_options.include_usage`). No `cachePoint` blocks are sent and there is no inference-profile retry.
- **Usage and cost.** Input, output and cached token counts are recorded from the backend's `usage`. If a backend still
  omits usage on a stream, or reports only the input or the output count, that call's usage is unknown (not zero)
  and the turn's cost is `null`, even when other calls of the turn report theirs. `openai_compatible` providers always
  report no cost (`null`, never zero), whatever their model ids, and `pricing` in their `models` is rejected at startup.
  Prices of the `openai` type are described in [OpenAI provider](#openai-provider).
- **Stop reason.** `finish_reason` is reported as `end_turn` (`stop`), `tool_use` (`tool_calls`) or `max_tokens`
  (`length`). A response's `model` name is used for usage and pricing only when it is one of the declared models;
  otherwise the requested id is kept.
- **Context overflow.** The usual wordings (`context_length_exceeded`, "maximum context length", "reduce the length of
  the messages", vLLM and LiteLLM variants) trigger the emergency re-truncation and then the provider's
  `fallback_model`.
- **Errors never leak secrets.** The API key, bearer tokens and the proxy URL are removed from error messages, logs,
  `/chat/health` and `repr`. An unreachable backend or a rejected key is reported at call time and in `/chat/health`;
  startup only checks configuration and the optional dependency.
- **Embeddings.** Through `POST {base_url}/embeddings`, for the models in the entry's
  [`embedding_models`](#embedding-models) (for `openai`, also the packaged `text-embedding-3-small`,
  `text-embedding-3-large` and `text-embedding-ada-002`).
- **Discovery.** With `discovery: true`, the ids from `GET {base_url}/models` filter the offered models of that provider;
  an empty intersection or any failure leaves the declared list (the whole catalog for `openai`). Ids the backend serves
  that are not in the catalog are never added.

#### OpenAI provider

A `type: openai` entry talks to api.openai.com (or any endpoint given as `base_url`) and needs no `models:`: its
catalog is the chat models of the `langchain-openai` profile table, with context window, output cap, tool calling and
reasoning flag. `credential_ref: env:OPENAI_API_KEY` (or just the `OPENAI_API_KEY` variable) supplies the key.

```yaml
- id: openai
  type: openai
  label: OpenAI
  credential_ref: env:OPENAI_API_KEY
  default_model: gpt-4o
  fallback_model: gpt-4o-mini
  available_models: [gpt-4o, gpt-4o-mini, o3] # default: every tool-calling model of the catalog
  discovery: true # GET /v1/models once at startup; offer only the models the key can use
  models: # optional: override fields of a catalog model, or add one (e.g. a fine-tune)
    - id: gpt-4o
      max_output_tokens: 8192 # only the fields written here change
    - id: ft:gpt-4o:acme::abc123
      max_input_tokens: 128000
      pricing: { input_per_million: 3.75, output_per_million: 15 }
```

- **Catalog.** Entries for a catalog id override only the fields they set; any other id is added (family `openai`).
  Embedding, image and realtime models are not in the catalog. Model ids are strict: an id that is neither in the
  catalog nor declared in `models` (a typo, or a model newer than the installed `langchain-openai`) fails at startup.
- **Requests.** Reasoning models (`o3`, `gpt-5`, ...) get no `temperature` or `top_p`; `max_tokens` is clamped to the
  model's output cap and sent as `max_completion_tokens`. `langchain-openai` sends some models (the `gpt-6` family with
  tools, `-pro` and codex models) to OpenAI's Responses API instead of Chat Completions; the adapter handles both: usage,
  streaming and the stop reason (`status` / `incomplete_details`, so a truncated answer is still `max_tokens`) are
  recorded the same way.
- **Cost.** Usage is priced from the packaged pricing table (`pricing.json`, standard-tier rates with the long-context
  tier above 272K input tokens) for the models it lists. A model without a price reports a `null` cost. A model's
  `pricing` in `models` overrides the packaged price; an explicit `AUTOCHAT_PRICING_TABLE` wins over both. OpenAI
  answers an alias such as `gpt-4o` with a dated snapshot name (`gpt-4o-2024-08-06`); usage and prices stay keyed by
  the model you selected, so the alias's price applies. See [Token Usage Tracking](token-usage-tracking#pricing).
- **Refreshing the catalog.** The catalog is whatever the installed `langchain-openai` ships, so new OpenAI models
  appear by upgrading it (`poetry update langchain-openai`; 1.1.0 or newer is required). A test fails when a packaged
  price names a model the upgraded package no longer lists. Packaged prices are refreshed by editing `pricing.json` and
  its `pricing_revision`.

##### TLS trust

Which certificate authorities are trusted is a property of the environment, not of a provider entry, so there is no
`ca_bundle` option. For a gateway signed by a private or corporate CA, set `REQUESTS_CA_BUNDLE` to the CA file in the
environment that starts the app, as you would for `requests` or `pip`. Python's httpx does not read that variable by
itself, so the OpenAI adapter honors it (for requests and for model discovery). `SSL_CERT_FILE` / `SSL_CERT_DIR`, which
httpx reads natively, take precedence when set. A `REQUESTS_CA_BUNDLE` naming a missing file fails startup. If the
gateway host is reached through a proxy that re-signs TLS, add the host to `NO_PROXY` instead (or as well); entries are matched with the destination port, so
`gateway.internal` and `gateway.internal:8000` both work.

**`credential_ref`** says where a provider's secret comes from; secrets are never written in the file, are held as
`SecretStr`, and never appear in logs, `repr()`, error messages, `/chat/health` or the bootstrap payload.

- `ambient`: no secret in the provider entry. For Bedrock the AWS credentials are found in this order: the entry's
  `aws_access_key_id` / `aws_secret_access_key` (and `aws_session_token`) references, if set; then
  `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` (and `AWS_SESSION_TOKEN`) from the process environment; then the same
  variables from the `.env` file in the working directory (skipped when `AWS_PROFILE` is set in the process environment:
  an explicit profile is not overridden); then boto3's chain (`AWS_PROFILE`, shared config
  `~/.aws`, instance/task IAM role), so an IAM role works with no static keys. Startup fails if none finds credentials.
- `env:<VAR_NAME>`: the value of that variable in the process environment, else in the `.env` file in the working
  directory (the process environment wins); startup fails if it is unset or empty in both. (A `secret_ref` for
  secret managers is planned.) Bedrock accepts only `ambient`.

**Startup validation.** The app fails to start for: no provider, duplicate ids, more than one `default: true`, an unknown
`type`, a missing required field (e.g. `base_url` for `openai_compatible`, `region` or `default_model` for `bedrock`),
a model outside the entry's declared `models` list, an invalid `proxy`, a `REQUESTS_CA_BUNDLE` file that does not exist, a provider
of an OpenAI type without the `langchain-openai` extra installed, an unresolved `env:` secret, both settings set (the `kb:populate` command and the maintenance scripts apply the same
"no provider" check), an unreadable or malformed file, a removed global setting (below), and
RAG enabled with an embeddings provider that has none (below). Error messages name the provider and field, never a value.

**Model settings come from the default provider.** `ChatConfig.model_id`, `fallback_model`, `available_models` and
`default_region` are read-only values derived from the default entry; per-session overrides from the settings sidebar
still apply on top. Bare model ids belong to the default provider.

> **Knowledge base embeddings.** `KB_EMBEDDING_MODEL` is a [model reference](#model-references). With `ENABLE_RAG=true`
> its provider must support embeddings and have an [embedding profile](#embedding-models) for it, otherwise startup
> fails. Its `dimensions` must also match the knowledge base's embedding column: always 1536 on SQLite, and
> `AUTOCHAT_KB_EMBEDDING_DIMENSIONS` (at most 2000) on pgvector. A bare id belongs to the default provider, so when the
> default is not Bedrock write `KB_EMBEDDING_MODEL=<bedrock provider id>:amazon.titan-embed-text-v1` (or a model of an
> OpenAI-style provider).
> The embedding client is only built when RAG is enabled, or when a session/message `enable_rag` override could enable it
> and the embeddings provider supports it; otherwise that override is rejected. A deployment without a knowledge base
> therefore needs no embeddings provider.

#### Embedding models

Vectors of different embedding models are not comparable, so each embedding model is described by an **embedding
profile**: the vector width and how to call it. Bedrock (`amazon.titan-embed-text-v1`, `amazon.titan-embed-text-v2:0`,
`cohere.embed-english-v3`, `cohere.embed-multilingual-v3`) and `openai` (`text-embedding-3-small`,
`text-embedding-3-large`, `text-embedding-ada-002`) ship profiles; any entry can add models or override fields of a
packaged one under `embedding_models`. `openai_compatible` has no packaged profiles.

```yaml
- id: gateway
  type: openai_compatible
  # ...
  embedding_models:
    - id: e5-large-v2
      dimensions: 1024 # required unless the provider type ships a profile for the id
      batch_size: 64 # texts per request (Bedrock: concurrent single-text requests); default 16, Bedrock 25
      max_input_tokens: 512 # longer texts are clipped (about 3 characters per token)
      max_batches_per_minute: 120 # throttles embedding-set builds (default: no limit); queries are never throttled
      query_prefix: "query: " # prepended to search queries, for models trained with prefixes (E5, BGE, nomic)
      document_prefix: "passage: " # prepended to knowledge-base chunks
- id: openai
  type: openai
  # ...
  embedding_models:
    - id: text-embedding-3-large
      dimensions: 1024 # overrides only this field; the packaged profile sends it with each request
```

`request_dimensions: true` sends `dimensions` with each request, for models whose output width is configurable (set on
the packaged Titan v2 and `text-embedding-3-*` profiles). A vector whose width differs from the profile fails the
request. Cohere models get `input_type` `search_query` or `search_document` automatically. Every model declared under
`embedding_models`, plus `KB_EMBEDDING_MODEL`, is a configured knowledge-base embedding model (one embedding set each;
see [RAG](rag-feature)).

#### Migrating from `AWS_*` and the global model variables (breaking change)

| Removed                                                                                   | Replacement                                                                                    |
| ----------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------- |
| `AWS_REGION`                                                                              | `region` on the Bedrock entry                                                                  |
| `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`                                              | unchanged in the process environment or `.env`; or `aws_access_key_id: env:<VAR>` on the entry |
| `AUTOCHAT_MODEL_ID`                                                                       | `default_model`                                                                                |
| `AUTOCHAT_FALLBACK_MODEL`                                                                 | `fallback_model`                                                                               |
| `AUTOCHAT_AVAILABLE_MODELS`                                                               | `available_models`                                                                             |
| `AUTOCHAT_DEFAULT_REGION`                                                                 | `default_region`                                                                               |
| `add_autolangchat(aws_region=...)`, `load_config(aws_region=...)`                         | `region` on the Bedrock entry                                                                  |
| `ChatConfig.aws_region`, `aws_access_key_id`, `aws_secret_access_key`, `get_aws_config()` | the provider entry                                                                             |

Setting any removed `AUTOCHAT_*` variable, or the `aws_region` override, fails startup with a message naming the
replacement. `AWS_REGION` no longer configures anything in the app (set `region` on the Bedrock entry). The AWS keys
still work as described under `credential_ref: ambient` above: `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` in the
`.env` file are used when the process environment has none, and an entry can name other variables with
`aws_access_key_id: env:MY_ACCESS_KEY_VAR` (also `aws_secret_access_key`, `aws_session_token`).
`AUTOCHAT_PROVIDERS` used to be the model-family allowlist (see the `AUTOCHAT_MODEL_FAMILY` migration note below); it now
holds the provider list.

Minimal migration:

```bash
# before
AWS_REGION=us-east-1
AUTOCHAT_MODEL_ID=us.anthropic.claude-sonnet-5

# after
AUTOCHAT_PROVIDERS='[{"id":"bedrock","type":"bedrock","label":"Amazon Bedrock","region":"us-east-1","default_model":"us.anthropic.claude-sonnet-5"}]'
```

### Generation parameters

| Env Variable             | Default | Description                   |
| ------------------------ | ------- | ----------------------------- |
| `AUTOCHAT_TEMPERATURE`   | `0.7`   | Response randomness (0.0–1.0) |
| `AUTOCHAT_MAX_TOKENS`    | `4096`  | Max tokens in model response  |
| `AUTOCHAT_TOP_P`         | `0.9`   | Top-p sampling parameter      |
| `AUTOCHAT_SYSTEM_PROMPT` | `None`  | Custom system prompt          |

> **Per-model capabilities.** `AUTOCHAT_TEMPERATURE`, `AUTOCHAT_TOP_P` and
> `AUTOCHAT_MAX_TOKENS` are applied according to what the selected model
> actually supports (from its [model profile](#model-profiles)): parameters a model
> rejects are dropped, `max_tokens` is clamped down to the model's
> `max_output_tokens` cap, and only one of `temperature`/`top_p` is ever sent
> (Bedrock Converse rejects requests carrying both). So a value that's valid
> for one model won't break another — it's simply ignored where unsupported.

#### Model references

Every model setting (`default_model`, `fallback_model` and `available_models` of a provider entry,
`AUTOCHAT_SUMMARIZATION_MODEL_ID`, `AUTOCHAT_CONVERSATION_TITLE_MODEL_ID`, `KB_EMBEDDING_MODEL`) and the `model_id` dynamic
override accept either form:

| Form                   | Example                                | Meaning                       |
| ---------------------- | -------------------------------------- | ----------------------------- |
| Bare model id          | `us.anthropic.claude-sonnet-5`         | Model on the default provider |
| `provider_id:model_id` | `bedrock:us.anthropic.claude-sonnet-5` | Model on the named provider   |

The text before the first `:` is a provider id only if a provider with that id exists, so Bedrock ids that
contain a colon (`amazon.nova-pro-v1:0`) stay bare. Values are normalized to the bare id when they name the
default provider. Every id must be in its provider's catalog (see [Model profiles](#model-profiles)).

#### Model profiles

Each provider describes its models with a `ModelProfile`; validation, the settings catalog, truncation
thresholds, the context budget and artifact/spill limits all read it from the model's own provider. Bedrock
profiles come from the langchain-aws profile table. `openai` profiles come from the langchain-openai profile table
(see [OpenAI provider](#openai-provider)), which the entry's `models:` list extends or overrides; `openai_compatible`
declares all of its models in that list (see [OpenAI-compatible providers](#openai-compatible-providers)), using the
field names below plus `id`.

| Field                  | Meaning                                                                       | Default without a profile           |
| ---------------------- | ----------------------------------------------------------------------------- | ----------------------------------- |
| `name`                 | Display name in the model picker and chat header                              | the model id                        |
| `family`               | Raw model-family key (`anthropic`); picks the chars/token ratios and group    | none (conservative ratios, "Other") |
| `max_input_tokens`     | Context window; truncation, context budget and artifact limits derive from it | `16384`                             |
| `max_output_tokens`    | Output cap; `max_tokens` is clamped to it                                     | unknown (`max_tokens` not clamped)  |
| `supports_temperature` | Whether `temperature` is sent                                                 | `true`                              |
| `supports_top_p`       | Whether `top_p` is sent                                                       | `true`                              |
| `tool_calling`         | Whether tools are bound                                                       | `true`                              |
| `reasoning`            | Reasoning model                                                               | `false`                             |
| `prompt_caching`       | Accepts Converse `cachePoint` blocks (Bedrock only)                           | `false`                             |
| `chars_per_token`      | Overrides the family's chars/token ratios for every content kind              | none                                |
| `pricing`              | Price per million input/output tokens (`openai` only)                         | none                                |

A provider without a catalog (`openai_compatible` with no `models`) accepts any model; a model it has no profile for
gets the defaults above, and startup logs a warning naming it (the context budget also warns once per model). Token limits must be positive
integers and `chars_per_token` a positive number.

### Prompt Caching

Bedrock [prompt caching](https://docs.aws.amazon.com/bedrock/latest/userguide/prompt-caching.html)
reuses the processed prompt prefix (tool schemas → system prompt → conversation)
between LLM calls, cutting latency and the cost of repeated input tokens.

| Env Variable                      | Default | Description                                                                                                                         |
| --------------------------------- | ------- | ----------------------------------------------------------------------------------------------------------------------------------- |
| `AUTOCHAT_PROMPT_CACHING_ENABLED` | `false` | Send `cachePoint` blocks to models that support prompt caching. Off by default until savings are measured for your workload.        |
| `AUTOCHAT_PROMPT_CACHE_TTL`       | `5m`    | Cache lifetime: `5m` or `1h`. `1h` is only sent to models that accept it (e.g. Claude 4.5+); other models use the 5-minute default. |

When enabled for a supported model (see `PROMPT_CACHE_PROFILES` in
`autolangchat/model_capabilities.py`, which records each model's minimum
cacheable prefix, checkpoint limit and accepted TTLs):

- **System prompt order.** The stable system prompt goes first and the per-turn
  knowledge-base / auth context after it, with a cache checkpoint between the
  two, so a retrieval turn still reuses the cached tools + system prompt.
- **History first.** The remaining checkpoints (Claude allows 4 per request) go
  on the newest request boundaries: the message that ends this call and the one
  that ended each earlier call. Round 2 of a tool loop reads what round 1
  wrote, and a follow-up message within the TTL reads the previous turn.
- **Minimum size.** A checkpoint is only placed once the prefix before it
  reaches the model's minimum (512–4,096 tokens depending on the model); a
  shorter prefix can't be cached anyway.
- **No stale content.** The cache is keyed on the exact prefix, so changing the
  system prompt (including via runtime config) or any earlier message simply
  misses the cache.

With the flag off, or on a model without prompt-caching support (e.g. OpenAI and
Llama models), requests are byte-identical to those sent without this feature.
Cache read/write token counts are reported separately — see
[Token Usage Tracking](token-usage-tracking.md#prompt-cache-tokens). To measure
hit rate, latency and cost on your model, run
`poetry run python scripts/benchmark_prompt_caching.py --compare`.

### Endpoints

| Env Variable                              | Default         | Description                                             |
| ----------------------------------------- | --------------- | ------------------------------------------------------- |
| `AUTOCHAT_CHAT_ENDPOINT`                  | `/chat`         | Chat route base path                                    |
| `AUTOCHAT_WEBSOCKET_ENDPOINT`             | `/chat/ws`      | WebSocket endpoint                                      |
| `AUTOCHAT_UI_ENDPOINT`                    | `/chat/ui`      | Site-root mount for the chat UI (React SPA)             |
| `AUTOCHAT_UI_DIST_DIR`                    | `frontend/dist` | Directory containing the built SPA                      |
| `AUTOCHAT_SSO_ALLOWED_RETURN_PREFIXES`    | UI path         | Comma-separated allowed post-SSO return path prefixes   |
| `AUTOCHAT_ENABLE_UI`                      | `true`          | Enable built-in chat UI                                 |
| `AUTOCHAT_UI_LOCK_INPUT_WHILE_RESPONDING` | `true`          | Disable chat input while waiting for assistant response |

### Tool Calling

| Env Variable                       | Default       | Description                                                       |
| ---------------------------------- | ------------- | ----------------------------------------------------------------- |
| `AUTOCHAT_MAX_TOOL_CALLS`          | _(unlimited)_ | Max tool calls per turn (omit or leave unset for no limit)        |
| `AUTOCHAT_OPENAPI_SPEC_FILE`       | `None`        | Path to external OpenAPI spec file                                |
| `AUTOCHAT_TOOL_RESPONSE_MAX_BYTES` | `67108864`    | Max bytes (64 MiB) of an HTTP tool response; over it is truncated |

A tool response over `AUTOCHAT_TOOL_RESPONSE_MAX_BYTES` is not parsed: reading stops and the tool returns a flagged
`truncated` result. See [Tool Calling — Response Size Limit](tool-calling.md#response-size-limit).

### Chat Turns

| Env Variable                             | Default | Description                                                     |
| ---------------------------------------- | ------- | --------------------------------------------------------------- |
| `AUTOCHAT_MAX_PARALLEL_REPLIES_PER_USER` | `6`     | Replies one user may run at once, however many tabs they run in |

A conversation runs one reply at a time; replies of different conversations run in parallel up to this limit,
which bounds Bedrock cost and server load. It must be positive. Only running replies count, not open
connections: a signed-in user's replies are counted across all of their tabs, and an unverified connection counts
its own. The count is per process (each worker counts its own connections). A `chat` over the limit is refused with
an `error` frame whose `code` is `parallel_reply_limit`. See [WebSocket protocol](websocket-client.md#messages-you-send).

### Session Artifacts

| Env Variable                              | Default     | Description                                                                 |
| ----------------------------------------- | ----------- | --------------------------------------------------------------------------- |
| `AUTOCHAT_ARTIFACT_ENABLED`               | `true`      | Enable automatic archiving of oversized messages for WebSocket graph turns  |
| `AUTOCHAT_ARTIFACT_MAX_AGE_SECONDS`       | `86400`     | Maximum payload lifetime in seconds, including while the connection is open |
| `AUTOCHAT_ARTIFACT_MAX_BYTES_PER_SESSION` | `201326592` | UTF-8 payload-byte quota per live connection (192 MiB)                      |
| `AUTOCHAT_ARTIFACT_MAX_ITEMS_PER_SESSION` | `128`       | Artifact-count quota per live connection, across its conversations          |
| `AUTOCHAT_ARTIFACT_MAX_BYTES`             | `536870912` | Total UTF-8 payload-byte quota per store/process (512 MiB)                  |
| `AUTOCHAT_ARTIFACT_READ_MAX_LINES`        | `1000`      | Maximum lines one `read_content_range` call may return (at most 1000)       |
| `AUTOCHAT_ARTIFACT_READ_MAX_BYTES`        | `65536`     | Maximum UTF-8 bytes one artifact read or search may return (at most 65536)  |

All numeric limits must be positive. There is no separate per-item cap.
Quotas exclude Python object overhead, transient serialization and existing
checkpoint copies; allow additional memory for those. Quota exhaustion fails
archiving explicitly rather than silently evicting content. Disabling artifacts
preserves ordinary message processing.

Archiving a tool result stores its text once (a text result as is, structured JSON pretty-printed, so a little
larger than its compact form), so keep `AUTOCHAT_ARTIFACT_MAX_BYTES_PER_SESSION` at least 3x
`AUTOCHAT_TOOL_RESPONSE_MAX_BYTES`; the defaults satisfy this. A user message is stored once as well.

Storage and quotas are worker-local, not shared across replicas. See
[Session artifacts](session-artifacts.md) for lifetime, ownership, deployment
constraints and the aggregate counters exposed under `sessions.artifacts` at
`GET {chat_endpoint}/stats` (admin only; see `AUTOCHAT_ADMIN_ENABLED`).

### Dynamic Parameter Overrides

| Env Variable                         | Default               | Description                                                                                                                                                                                                 |
| ------------------------------------ | --------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `AUTOCHAT_ENABLE_DYNAMIC_OVERRIDES`  | `false`               | Master switch allowing end users to override LLM params/feature toggles per message or per session via WebSocket metadata                                                                                   |
| `AUTOCHAT_ALLOWED_DYNAMIC_OVERRIDES` | _(none)_              | Comma-separated allowlist of overridable parameter names. When unset and the master switch is on, all overridable params are allowed                                                                        |
| `AUTOCHAT_ENABLE_CONFIG_SIDEBAR`     | `false`               | Whether to show the dynamic parameter overrides settings sidebar in the chat UI                                                                                                                             |
| `available_models` (provider entry)  | tool-capable profiles | Comma-separated model IDs offered in the sidebar's `model_id` dropdown                                                                                                                                      |
| `AUTOCHAT_MODEL_FAMILY`              | _(all families)_      | Comma-separated allowlist of model families (the model vendor, e.g. `Anthropic,Meta,OpenAI`) offered in the sidebar's `model_id` dropdown, matched case-insensitively against family labels                 |
| `AUTOCHAT_MODEL_DISCOVERY_ENABLED`   | `true`                | Filter the dropdown to models this AWS account can actually invoke in this region, by querying the Bedrock control plane once at startup (Bedrock only; other providers use their entry's `discovery` flag) |

> When the default provider's `available_models` is unset, the dropdown is the default provider's model catalog (for Bedrock, the langchain-aws profile table) and includes every model that supports tool calling. Models are grouped by model family and labeled with each profile's human-readable `name`. Set `available_models` on the provider entry to restrict the dropdown to a comma-separated subset.
>
> `AUTOCHAT_MODEL_FAMILY` filters whichever model list is already in effect (the provider's `available_models`, or the full built-in catalog) down to models from the given families only — e.g. `AUTOCHAT_MODEL_FAMILY=Anthropic,Meta,OpenAI` limits the sidebar to those three vendors regardless of how many models each has. Family names are matched case-insensitively against the labels produced by `get_model_family()`/`MODEL_FAMILY_DISPLAY_NAMES`, and unrecognized names are rejected at startup (server refuses to start, same as an unknown `model_id`).
>
> **Migrating from `AUTOCHAT_PROVIDERS`.** "Provider" is reserved for the LLM backend a request is sent to, so the model-vendor concept was renamed to **model family**. This is a breaking change:
>
> - `AUTOCHAT_PROVIDERS` no longer holds the model-family allowlist (that is `AUTOCHAT_MODEL_FAMILY`, with the same comma-separated values); the name now carries the LLM provider list as JSON, so an old value such as `Anthropic,Meta` fails startup with an error pointing to `AUTOCHAT_MODEL_FAMILY`. The `providers=` override of `load_config()` is likewise rejected with a `ConfigurationError` pointing to `model_family=`.
> - The `token_usage_events.provider` column is now `model_family`. SQLite and Postgres databases are migrated automatically on startup (an idempotent `RENAME COLUMN`; re-running is a no-op and existing rows are kept, so usage and cost reports are unchanged). Stop old instances before upgrading: an old instance still writes `provider` and fails against the renamed column. If you provision Postgres separately (`init_schema=False`), re-apply `autolangchat/db/sql/token_usage_schema.sql`.
> - Custom pricing tables are unaffected: keys stay `family:model_id` (e.g. `anthropic:anthropic.claude-sonnet-5`), the same lowercase value as before. A table can additionally scope prices to a provider under `providers.<provider_id>.models`, which takes precedence over the model-only `models` entries; a model that is in neither is unpriced and its cost is reported as `null`, never zero (see [Token Usage Tracking](token-usage-tracking.md#pricing)).
> - The bootstrap config served to the SPA (`available_models[]` and `available_model_groups[]`) now uses `model_family` instead of `provider`. Custom frontends reading those keys must be updated; the bundled SPA already is.
> - Python API: `get_model_provider()` → `get_model_family()`, `PROVIDER_DISPLAY_NAMES` → `MODEL_FAMILY_DISPLAY_NAMES`, `provider_for_model()` → `family_for_model()`, `ContextBudget.provider` → `ContextBudget.model_family`, and `UsageLedger.record(provider=...)` → `record(model_family=...)`. `scripts/calibrate_context_budget.py` flags are now `--families` / `--per-family`.
>
> Discovery runs per provider: a provider's entry must have `discovery` on (the default for Bedrock; `GET {base_url}/models` for the OpenAI types, off by default), and for Bedrock `AUTOCHAT_MODEL_DISCOVERY_ENABLED` must be on too. Each provider's models are filtered by its own ids.
>
> `AUTOCHAT_MODEL_DISCOVERY_ENABLED` addresses a gap the Bedrock profile table can't: it is a **static table compiled into the installed langchain-aws release**, so it describes models that exist somewhere in AWS rather than models _this_ account can invoke in _this_ region. Selecting one of the gaps fails at call time with `ValidationException: The provided model identifier is invalid` — in `us-west-2` this affected 25 of 65 catalog entries: other regions' inference profiles (`eu.`/`jp.`/`au.` prefixes), models not offered in the account (`openai.gpt-5.4`, `openai.gpt-5.5`), and ids whose invocable form carries a version suffix the profile table omits (`openai.gpt-oss-120b` vs `openai.gpt-oss-120b-1:0`). When enabled, the plugin calls `ListFoundationModels` + `ListInferenceProfiles` once during startup and intersects the result with the catalog. Requires the `bedrock:ListFoundationModels` IAM action (and `bedrock:ListInferenceProfiles` for region-prefixed ids — if only that one is denied, foundation-model ids are still used and a warning is logged). Any failure, denial or timeout degrades to the unfiltered catalog, so discovery never blocks startup. Note that `ListFoundationModels` reports models _offered_ in the region and does not reflect per-model access grants, so a listed model can still fail with `AccessDeniedException` until access is requested in the Bedrock console.
>
> `model_id`, `fallback_model`, and every entry in `available_models` must be in the model catalog of its provider (see [Model profiles](#model-profiles)) — the server refuses to start otherwise. The backend continues to use the raw `model_id` internally. The `temperature` and `top_p` sliders are shown or hidden together based on the selected model's `supports_temperature` profile flag (models that disable temperature sampling generally don't accept `top_p` either). The `max_tokens` control's upper bound is capped to the selected model's `max_output_tokens` profile value; switching models or resetting to defaults clamps the current value down (and persists the clamped value) if it would otherwise exceed the new model's limit. The `kb_top_k_results` and `kb_similarity_threshold` controls are only shown while `enable_rag` is on.
>
> Overridable parameters: `model_id`, `temperature`, `max_tokens`, `top_p`, `enable_ai_summarization`, `enable_rag`, `kb_top_k_results`, `kb_similarity_threshold`. `max_tool_calls` and `preserve_system_message` are intentionally excluded for now.

### Persisted User Settings

| Env Variable                                 | Default | Description                                                                                                            |
| -------------------------------------------- | ------- | ---------------------------------------------------------------------------------------------------------------------- |
| `AUTOCHAT_USER_SETTINGS_PERSISTENCE_ENABLED` | `true`  | Persist each authenticated user's sidebar configuration so it survives refresh, reconnect, a new session and redeploys |

> This is the only setting. The backend and database are inferred from whatever the app already uses: Postgres when an enabled conversation/feedback/token-usage store is on `postgres` (or the KB is on `pgvector`), otherwise the SQLite file resolved from `AUTOCHAT_CONVERSATION_DB_PATH` → `AUTOCHAT_FEEDBACK_DATABASE_PATH` → `KB_DATABASE_PATH`.
>
> Requires `AUTOCHAT_ENABLE_DYNAMIC_OVERRIDES=true`. One row per user (`user_id` primary key) holding an opaque JSON document of the overridable parameters above — there is deliberately no typed schema, since the meaningful parameter set varies per model. The row is created empty on the first authenticated connect (race safe) and only ever stores the parameters the user actually changed, so later changes to the global defaults still reach existing users. On every connect it is loaded, reconciled against the current config (a model that is no longer available, or a `max_tokens` above the selected model's cap, is dropped and reported in the `config_updated` message's `rejected_overrides`), and pushed to the client. `config_update` writes the active set back; `config_reset` empties the row rather than deleting it.
>
> The user's provider is stored as `provider` next to `model_id` (it is derived from the model's `provider_id:model_id` key, so it needs no separate setting) and follows the `model_id` entry of `AUTOCHAT_ALLOWED_DYNAMIC_OVERRIDES`. If the stored provider is no longer configured or available, neither it nor its model is applied: the session falls back to the default provider and model, the stale pair is removed from the row, and the reason is reported in `rejected_overrides`. See [provider selection](websocket-client.md#messages-you-send) for the pairing rules.
>
> Anonymous (unauthenticated) connections are unaffected — nothing is written and overrides stay session-scoped. If no usable database can be resolved, or the store cannot be opened at startup, the feature is disabled in place; chat keeps working with session-only overrides.

### Skills

| Env Variable                            | Default | Description                                                           |
| --------------------------------------- | ------- | --------------------------------------------------------------------- |
| `AUTOCHAT_SKILLS_PERSISTENCE_ENABLED`   | `true`  | Master switch for the admin-managed [skill](skills) store             |
| `AUTOCHAT_SKILL_INSTRUCTIONS_MAX_CHARS` | `32000` | Maximum length of a skill's `instructions`                            |
| `AUTOCHAT_SKILL_DESCRIPTION_MAX_CHARS`  | `300`   | Maximum length of a skill's `description` (shown in the user catalog) |
| `AUTOCHAT_SKILL_MAX_PARAMETERS`         | `20`    | Maximum number of parameters a skill may declare                      |
| `AUTOCHAT_SKILL_PARAM_VALUE_MAX_CHARS`  | `4000`  | Maximum length of one parameter value passed to `load_skill`          |
| `AUTOCHAT_SKILL_CATALOG_MAX_CHARS`      | `4000`  | Maximum length of the "Available skills" list in the system prompt    |

> There are no skill-specific storage settings. Like [persisted user settings](#persisted-user-settings), the backend and database are inferred from whatever the app already uses (Postgres when an enabled conversation/feedback/token-usage store is on `postgres`, or the KB is on `pgvector`; otherwise the SQLite file resolved from `AUTOCHAT_CONVERSATION_DB_PATH` → `AUTOCHAT_FEEDBACK_DATABASE_PATH` → `AUTOCHAT_TOKEN_USAGE_DATABASE_PATH` → `KB_DATABASE_PATH`). The three limits must be positive and are checked when a skill is created or replaced.
>
> If no usable database can be resolved, or the store cannot be opened at startup, skills are disabled in place and chat keeps working. The admin routes (`/admin/skills*`) additionally require `AUTOCHAT_ADMIN_ENABLED=true`. See [Skills](skills).

### Session Management

| Env Variable                         | Default | Description                                                                               |
| ------------------------------------ | ------- | ----------------------------------------------------------------------------------------- |
| `AUTOCHAT_MAX_SESSIONS`              | `1000`  | Max concurrent sessions                                                                   |
| `AUTOCHAT_SESSION_TIMEOUT`           | `86400` | Idle-connection timeout (seconds) before the background sweep removes a WebSocket session |
| `AUTOCHAT_MAX_CONVERSATION_MESSAGES` | `20`    | Max messages in history (count-based trim)                                                |

### Error Handling & Retries

| Env Variable                   | Default | Description                   |
| ------------------------------ | ------- | ----------------------------- |
| `AUTOCHAT_MAX_RETRIES`         | `3`     | Max retry attempts            |
| `AUTOCHAT_RETRY_DELAY`         | `1.0`   | Initial retry delay (seconds) |
| `AUTOCHAT_EXPONENTIAL_BACKOFF` | `true`  | Use exponential backoff       |

### Token Budget / Truncation

> These thresholds are **no longer configurable** via env
> var — they are computed automatically from the selected model's `max_input_tokens` (from its
> [model profile](#model-profiles); `16384` for a model without one), scaled
> proportionally from the values below (tuned for a 1,000,000-token model).
> To change truncation behavior, change `default_model` instead. See
> [token-management.md](token-management.md#configuration) for details.

| Setting (computed, not an env var)  | Default (1M-token model) | Description                                             |
| ----------------------------------- | ------------------------ | ------------------------------------------------------- |
| `single_msg_length_threshold`       | `500000`                 | Chars that trigger per-message truncation               |
| `single_msg_truncation_target`      | `425000`                 | Target chars after per-message truncation               |
| `history_total_length_threshold`    | `650000`                 | Total history chars that trigger Stage 2                |
| `history_msg_length_threshold`      | `100000`                 | Per-message threshold in Stage 2                        |
| `history_msg_truncation_target`     | `85000`                  | Per-message target in Stage 2                           |
| `AUTOCHAT_MAX_TRUNCATION_RECURSION` | `3`                      | Max recursion for safety-net halving (still an env var) |

| Env Variable                              | Default | Description                                                                                                                                                                           |
| ----------------------------------------- | ------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `AUTOCHAT_CONTEXT_BUDGET_SAFETY_FRACTION` | `0.10`  | Share of the model's `max_input_tokens` the input-token estimator holds back for estimate error (`0.0`–`0.5`). See [token-management.md](token-management.md#how-oversize-is-decided) |

### AI Summarization

| Env Variable                         | Default | Description                                                                                                                                                              |
| ------------------------------------ | ------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `AUTOCHAT_ENABLE_AI_SUMMARIZATION`   | `false` | Enable LLM-based summarization instead of truncation                                                                                                                     |
| `AUTOCHAT_SUMMARIZATION_MODEL_ID`    | `None`  | Bedrock model id for summarization LLM calls. Falls back to the default model when unset                                                                                 |
| `AUTOCHAT_SUMMARIZATION_TEMPERATURE` | `None`  | Sampling temperature for summarization (0.0–1.0). When unset (and `AUTOCHAT_SUMMARIZATION_TOP_P` is also unset), falls back to `DEFAULT_SUMMARIZATION_TEMPERATURE` (0.7) |
| `AUTOCHAT_SUMMARIZATION_MAX_TOKENS`  | `None`  | Max tokens for summarization responses. Falls back to `AUTOCHAT_MAX_TOKENS` when unset                                                                                   |
| `AUTOCHAT_SUMMARIZATION_TOP_P`       | `None`  | Top-p sampling for summarization (0.0–1.0). Only applied when no summarization temperature is in effect                                                                  |

### Authentication

| Env Variable                         | Default   | Description                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                |
| ------------------------------------ | --------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `AUTOCHAT_ENABLE_TOOL_AUTH`          | `false`   | Enable authentication for tool call requests                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                               |
| `AUTOCHAT_SUPPORTED_AUTH_TYPES`      | all types | Auth types accepted (list, set in code)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    |
| `AUTOCHAT_DEFAULT_AUTH_TYPE`         | _(none)_  | Pre-select this auth type in the UI modal                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                  |
| `AUTOCHAT_AUTH_EXPIRATION_BEHAVIOUR` | `none`    | How to handle credential expiration mid-session: `none` (legacy — expired tool calls surface a plain HTTP 401 to the LLM), `proactive` (check the SSO access token's expiry at each message boundary and silently refresh it, or send `auth_expired` if no refresh path exists — never inspects tool-call results), `reactive` (intercept a tool call's 401, refresh once, and retry, or send `auth_expired` on failure), `both` (apply both checks). Manual bearer tokens have no server-side refresh path and always go straight to `auth_expired` once a tool call 401s under `reactive`/`both` (the only modes that intercept tool-call results at all). See [sso.md](sso.md#session-expired-vs-auth-expiration-handling) for details. |

### MCP (Model Context Protocol)

| Env Variable            | Default     | Description                                                                                                               |
| ----------------------- | ----------- | ------------------------------------------------------------------------------------------------------------------------- |
| `AUTOCHAT_MCP_ENABLED`  | `false`     | Master switch for the MCP Streamable HTTP endpoint. Requires the optional `[mcp]` extra (`pip install autolangchat[mcp]`) |
| `AUTOCHAT_MCP_ENDPOINT` | `/chat/mcp` | Endpoint path for the MCP server, mounted when `AUTOCHAT_MCP_ENABLED` is true                                             |

Exposes the same OpenAPI-derived tools already available to the LangGraph/Bedrock chat loop to MCP clients (Claude Desktop, VS Code Copilot, etc.) as a pure `tools/list`/`tools/call` provider — MCP clients bring their own LLM and tool-calling loop, so the chat loop itself is not reused for this endpoint. Session-bound internal tools such as the [artifact readers](session-artifacts.md#assistant-tools) are not exposed over MCP: they are left out of `tools/list` and rejected by `tools/call`.

**Auth** is extracted per-request from the incoming HTTP headers (no separate env vars — it mirrors `AUTOCHAT_SUPPORTED_AUTH_TYPES`), detected in this order:

| Auth type                 | Header(s)                                                                                       | Notes                                                                                                                                                                                                                                                                                                                                                                                                       |
| ------------------------- | ----------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Bearer token              | `Authorization: Bearer <token>`                                                                 | Forwarded as-is to the target API                                                                                                                                                                                                                                                                                                                                                                           |
| Basic auth                | `Authorization: Basic <base64(user:pass)>`                                                      | Standard HTTP Basic                                                                                                                                                                                                                                                                                                                                                                                         |
| OAuth2 Client Credentials | `X-OAuth2-Client-Id`, `X-OAuth2-Client-Secret`, `X-OAuth2-Token-Url`, optional `X-OAuth2-Scope` | All three required headers must be present together; a fresh token exchange happens on every request (no cross-request caching, since the MCP session manager is stateless)                                                                                                                                                                                                                                 |
| API key                   | `X-API-Key`                                                                                     |                                                                                                                                                                                                                                                                                                                                                                                                             |
| Custom headers            | `X-Forward-<Name>`                                                                              | Forwarded verbatim as `<Name>` (prefix stripped)                                                                                                                                                                                                                                                                                                                                                            |
| SSO                       | `Authorization: Bearer <session_token>`                                                         | Only recognized when `AUTOCHAT_SSO_ENABLED=true`. The `session_token` comes from the existing `/chat/auth/sso/login` web flow (unchanged) — the MCP layer swaps in the underlying IdP access token for the actual tool call. When enabled, `/.well-known/oauth-protected-resource` and `/.well-known/oauth-authorization-server` are also published so spec-compliant MCP clients can auto-discover the IdP |

If none of the above match, the tool call executes unauthenticated (unless `AUTOCHAT_REQUIRE_TOOL_AUTH=true`, in which case the request is rejected with an error instead).

**Example MCP client configs** (VS Code `mcp.json` — see [Add and manage MCP servers](https://code.visualstudio.com/docs/agent-customization/mcp-servers) for other clients/formats):

```jsonc
// Bearer token
{
  "servers": {
    "my-api": {
      "type": "http",
      "url": "http://localhost:8000/chat/mcp",
      "headers": { "Authorization": "Bearer ${input:my_api_token}" }
    }
  },
  "inputs": [{ "id": "my_api_token", "type": "promptString", "description": "Bearer token", "password": true }]
}
```

```jsonc
// Basic auth
{
  "servers": {
    "my-api": {
      "type": "http",
      "url": "http://localhost:8000/chat/mcp",
      "headers": { "Authorization": "Basic ${input:my_api_basic_b64}" }
    }
  },
  "inputs": [{ "id": "my_api_basic_b64", "type": "promptString", "description": "base64(user:pass)", "password": true }]
}
```

```jsonc
// API key
{
  "servers": {
    "my-api": {
      "type": "http",
      "url": "http://localhost:8000/chat/mcp",
      "headers": { "X-API-Key": "${input:my_api_key}" }
    }
  },
  "inputs": [{ "id": "my_api_key", "type": "promptString", "description": "API key", "password": true }]
}
```

```jsonc
// OAuth2 Client Credentials
{
  "servers": {
    "my-api": {
      "type": "http",
      "url": "http://localhost:8000/chat/mcp",
      "headers": {
        "X-OAuth2-Client-Id": "${input:my_api_client_id}",
        "X-OAuth2-Client-Secret": "${input:my_api_client_secret}",
        "X-OAuth2-Token-Url": "https://idp.example.com/oauth2/token"
      }
    }
  },
  "inputs": [
    { "id": "my_api_client_id", "type": "promptString", "description": "OAuth2 client_id" },
    { "id": "my_api_client_secret", "type": "promptString", "description": "OAuth2 client_secret", "password": true }
  ]
}
```

```jsonc
// Custom headers (forwarded as Tenant-Id, Region)
{
  "servers": {
    "my-api": {
      "type": "http",
      "url": "http://localhost:8000/chat/mcp",
      "headers": { "X-Forward-Tenant-Id": "acme", "X-Forward-Region": "us-east" }
    }
  }
}
```

```jsonc
// SSO — session_token obtained by visiting http://localhost:8000/chat/auth/sso/login
// in a browser first, then presented the same way as a bearer token
{
  "servers": {
    "my-api": {
      "type": "http",
      "url": "http://localhost:8000/chat/mcp",
      "headers": { "Authorization": "Bearer ${input:my_api_sso_session_token}" }
    }
  },
  "inputs": [
    { "id": "my_api_sso_session_token", "type": "promptString", "description": "SSO session_token", "password": true }
  ]
}
```

> Since `${input:...}` values are cached by the MCP client after the first prompt (not re-validated against expiry), rotate the input `id` (e.g. append a version/date suffix) to force a fresh prompt when a credential is rotated — or hardcode the header values directly in `mcp.json` if your rotation cadence makes that simpler, keeping in mind the file is plaintext and may be swept up by the client's own settings-sync feature if enabled.

| Env Variable         | Default | Description                             |
| -------------------- | ------- | --------------------------------------- |
| `AUTOCHAT_LOG_LEVEL` | `INFO`  | Log level (DEBUG, INFO, WARNING, ERROR) |

### Knowledge Base / RAG

| Env Variable              | Default                      | Description                                                                                                                 |
| ------------------------- | ---------------------------- | --------------------------------------------------------------------------------------------------------------------------- |
| `ENABLE_RAG`              | `false`                      | Enable Retrieval-Augmented Generation with knowledge base                                                                   |
| `KB_SOURCES_CONFIG`       | `kb_sources.yaml`            | Path to YAML file defining KB content sources                                                                               |
| `KB_POPULATE_ON_STARTUP`  | `false`                      | Auto-populate KB on startup (dev only)                                                                                      |
| `KB_ALLOW_EMPTY`          | `false`                      | Allow app to start with empty KB                                                                                            |
| `KB_EMBEDDING_MODEL`      | `amazon.titan-embed-text-v1` | Embedding model reference (`provider_id:model_id`); its provider must have an [embedding profile](#embedding-models) for it |
| `KB_CHUNK_SIZE`           | `512`                        | Token size for text chunks                                                                                                  |
| `KB_CHUNK_OVERLAP`        | `100`                        | Token overlap between chunks                                                                                                |
| `KB_TOP_K_RESULTS`        | `5`                          | Number of top chunks to retrieve per query                                                                                  |
| `KB_SIMILARITY_THRESHOLD` | `0.3`                        | Minimum similarity score for results                                                                                        |
| `KB_SEMANTIC_WEIGHT`      | `0.7`                        | Weight for semantic (embedding) score in hybrid search                                                                      |
| `KB_KEYWORD_WEIGHT`       | `0.3`                        | Weight for keyword (FTS) score in hybrid search                                                                             |

### KB Storage Backend

| Env Variable                       | Default                  | Description                                       |
| ---------------------------------- | ------------------------ | ------------------------------------------------- |
| `AUTOCHAT_KB_STORAGE_TYPE`         | `sqlite`                 | Storage backend: `sqlite` or `pgvector`           |
| `KB_DATABASE_PATH`                 | `data/knowledge_base.db` | SQLite database file path (sqlite backend only)   |
| `AUTOCHAT_KB_POSTGRES_URL`         | _(none)_                 | PostgreSQL connection URL (pgvector backend only) |
| `AUTOCHAT_KB_POSTGRES_POOL_SIZE`   | `5`                      | Connection pool size for PostgreSQL               |
| `AUTOCHAT_KB_EMBEDDING_DIMENSIONS` | `1536`                   | Embedding vector dimensions (must match model)    |

### KB Embedding Sets

| Env Variable                                    | Default | Description                                                                           |
| ----------------------------------------------- | ------- | ------------------------------------------------------------------------------------- |
| `AUTOCHAT_KB_EMBEDDING_SETS_ENABLED`            | `false` | Synchronize the embedding sets (one per embedding model) in the background at startup |
| `AUTOCHAT_KB_EMBEDDING_BUILD_MAX_ATTEMPTS`      | `3`     | Passes over a failing chunk per build before it is left failed (set `degraded`)       |
| `AUTOCHAT_KB_EMBEDDING_BUILD_PROGRESS_INTERVAL` | `30`    | Seconds between build progress log lines                                              |

> See [RAG Feature](rag-feature#embedding-sets) for the lifecycle, the admin API and the `kb embedding-sets` CLI.

> See [RAG Feature](rag-feature) for storage backend details, Docker Compose setup, and production recommendations.

---

## Code-Only Settings

These must be passed directly to `add_autolangchat()`:

| Parameter              | Type        | Description                        |
| ---------------------- | ----------- | ---------------------------------- |
| `allowed_paths`        | `List[str]` | API paths the AI can call as tools |
| `excluded_paths`       | `List[str]` | API paths to hide from AI          |
| `cors_origins`         | `List[str]` | CORS allowed origins               |
| `supported_auth_types` | `List[str]` | Auth types allowed                 |

---

## Overriding .env Values in Code

```python
autolangchat_plugin = add_autolangchat(
    app,
    model_id="us.anthropic.claude-sonnet-5",  # overrides the default provider's default_model
    temperature=0.3,
    max_tokens=8192,
    system_prompt="You are a helpful customer support assistant.",
    allowed_paths=["/api/products", "/api/orders"],
    enable_ui=True
)
```

---

## Environment Files

The plugin automatically selects the `.env` file:

- Under `pytest`: uses `.env.test`
- Otherwise: uses `.env`
