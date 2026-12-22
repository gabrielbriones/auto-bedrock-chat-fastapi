# RAG Feature

The plugin includes a full **Retrieval-Augmented Generation (RAG)** pipeline. You can build a knowledge base from websites or local files, store it in a knowledge-base backend, and have the AI automatically search it before answering user questions.

Two storage backends are supported:

- **SQLite** (default) — zero-config, great for development and single-instance deployments
- **PostgreSQL + pgvector** — production-ready, supports concurrent access, horizontal scaling, and persistent storage

---

## Architecture

```
Web / Local Files
       │
       ▼
  ContentCrawler          # Fetches and parses content
       │
       ▼
  EmbeddingPipeline       # Chunks text → Bedrock Titan embeddings (1536d)
       │
       ▼
  BaseKBStore             # Abstract interface for KB storage
   ┌───┴───┐
   │       │
SQLiteKB  PgVectorKB      # SQLite-vec / PostgreSQL+pgvector
   Store   Store
       │
       ▼  (on every user message)
  Hybrid Search           # Semantic + keyword search → top-K chunks
       │
       ▼
  System Prompt Injection # Relevant chunks added to AI context
       │
       ▼
  AI Response             # Grounded in knowledge base content
```

---

## Quick Start

### 1. Install Dependencies

```bash
# Core (includes SQLite backend)
poetry install

# With PostgreSQL backend
poetry install --extras postgres
# or: pip install ".[postgres]"
```

### 2. Build a Knowledge Base

```python
import asyncio
from autolangchat.rag.content_crawler import ContentCrawler
from autolangchat.rag.embedding_pipeline import EmbeddingPipeline
from autolangchat.db import create_kb_store
from autolangchat.providers import get_provider_registry
from autolangchat.config import ChatConfig

async def build_kb():
    config = ChatConfig()
    # Embeddings come from the provider that KB_EMBEDDING_MODEL names (Bedrock only for now)
    client = get_provider_registry(config).build_embeddings(config.kb_embedding_model)
    db = create_kb_store(config)  # uses kb_storage_type from config
    crawler = ContentCrawler()
    pipeline = EmbeddingPipeline(embedding_client=client, kb_store=db, config=config)

    # Crawl a website
    documents = await crawler.crawl_url(
        url="https://docs.example.com/",
        source="docs",
        topic="documentation",
        max_depth=2
    )

    # Build embeddings and store in DB
    await pipeline.process_documents(documents)
    print(f"Indexed {len(documents)} documents")

asyncio.run(build_kb())
```

### 3. Attach to the Plugin

```python
from fastapi import FastAPI
from autolangchat import add_autolangchat

app = FastAPI()

# The plugin creates the appropriate KB store based on config:
#   AUTOCHAT_KB_STORAGE_TYPE=sqlite   → uses SQLite (default)
#   AUTOCHAT_KB_STORAGE_TYPE=pgvector → uses PostgreSQL+pgvector
autolangchat_plugin = add_autolangchat(app, enable_rag=True)
```

---

## ContentCrawler

Fetches and parses web pages or local Markdown files.

```python
from autolangchat.rag.content_crawler import ContentCrawler

crawler = ContentCrawler(
    max_concurrent=5,      # concurrent requests
    rate_limit_delay=1.0,  # seconds between requests
    timeout=30
)

# Crawl a single URL
docs = await crawler.crawl_url(
    url="https://docs.example.com/guide",
    source="guide",
    topic="quickstart"
)

# Crawl an entire site (recursive)
docs = await crawler.crawl_site(
    base_url="https://docs.example.com/",
    max_depth=3,
    max_pages=200,
    allowed_domains=["docs.example.com"]
)

# Load local Markdown files
docs = crawler.load_local_files(
    directory="./docs",
    glob_pattern="**/*.md",
    source="internal-docs"
)
```

---

## EmbeddingPipeline

Chunks documents and generates vector embeddings. `KB_EMBEDDING_MODEL` is a model reference (`provider_id:model_id`; a bare id belongs to the default provider), and with `ENABLE_RAG=true` startup fails unless its provider supports embeddings and has an embedding profile for it (Bedrock and OpenAI models ship one; others are declared under `embedding_models`) — see [Configuration](configuration.md#embedding-models).

```python
from autolangchat.rag.embedding_pipeline import EmbeddingPipeline, TextChunker

chunker = TextChunker(
    chunk_size=512,    # tokens per chunk
    chunk_overlap=100, # overlap between chunks
    min_chunk_size=50  # minimum words
)

pipeline = EmbeddingPipeline(
  embedding_client=client,
  kb_store=db,
    chunker=chunker,
  config=config,
    batch_size=25,
    cache_dir=".embedding_cache"  # avoids re-embedding unchanged content
)

await pipeline.process_documents(documents)
```

**Packaged embedding models** (any other model is declared under the provider's `embedding_models`):

| Provider type | Model                          | Dimensions                    |
| ------------- | ------------------------------ | ----------------------------- |
| `bedrock`     | `amazon.titan-embed-text-v1`   | 1536 (default)                |
| `bedrock`     | `amazon.titan-embed-text-v2:0` | 1024 (configurable: 256, 512) |
| `bedrock`     | `cohere.embed-english-v3`      | 1024                          |
| `bedrock`     | `cohere.embed-multilingual-v3` | 1024                          |
| `openai`      | `text-embedding-3-small`       | 1536 (configurable)           |
| `openai`      | `text-embedding-3-large`       | 3072 (configurable)           |
| `openai`      | `text-embedding-ada-002`       | 1536                          |

---

## Storage Backends

The KB storage layer is abstracted behind `BaseKBStore`. A factory function `create_kb_store(config)` creates the right implementation based on the `AUTOCHAT_KB_STORAGE_TYPE` setting.

### Backend Comparison

| Feature            | SQLite                          | PostgreSQL + pgvector              |
| ------------------ | ------------------------------- | ---------------------------------- |
| Setup              | Zero-config                     | Requires PostgreSQL server         |
| Concurrent writes  | Single writer                   | Full MVCC concurrency              |
| Horizontal scaling | No (file-based)                 | Yes (shared database)              |
| Persistence        | Volume mount required in Docker | Built-in                           |
| Connection pooling | No                              | Yes (configurable pool size)       |
| Vector search      | `sqlite-vec` cosine similarity  | pgvector HNSW cosine distance      |
| Full-text search   | FTS5 (BM25)                     | `tsvector` + GIN index (`ts_rank`) |
| Best for           | Development, single-instance    | Production, multi-instance         |

### SQLite (default)

No configuration needed — works out of the box.

```bash
# .env
AUTOCHAT_KB_STORAGE_TYPE=sqlite    # default
KB_DATABASE_PATH=data/knowledge_base.db
```

**Limitations:** single-writer, no concurrent access from multiple app instances, data lives on the filesystem.

### PostgreSQL + pgvector

Requires PostgreSQL with the [pgvector](https://github.com/pgvector/pgvector) extension. The plugin auto-creates tables and indexes on first connection.

```bash
# .env
AUTOCHAT_KB_STORAGE_TYPE=pgvector
AUTOCHAT_KB_POSTGRES_URL=postgresql://kb_user:kb_password@localhost:5432/knowledge_base
AUTOCHAT_KB_POSTGRES_POOL_SIZE=5
AUTOCHAT_KB_EMBEDDING_DIMENSIONS=1536
```

Install the optional dependency:

```bash
pip install "autolangchat[postgres]"
# or: poetry install --extras postgres
```

### Docker Compose

The default `docker-compose.yml` runs both the app and PostgreSQL+pgvector:

```bash
# PostgreSQL mode (default)
docker compose up --build

# Populate the knowledge base
docker compose exec autolangchat \
  python -m autolangchat.commands.kb populate
```

For SQLite-only mode (no PostgreSQL container):

```bash
docker compose -f docker-compose.yml -f docker-compose.sqlite.yml up --build
```

### Production Recommendations

- **Connection pool size:** Start with 5 (default). Increase to 10–20 for high-traffic deployments. Each app instance maintains its own pool.
- **Embedding dimensions:** Must match your embedding model output. Default is 1536 (Amazon Titan Embed Text v1).
- **Backups:** Use `pg_dump` or continuous archiving. The pgvector data is stored in regular PostgreSQL tables.
- **Monitoring:** Standard PostgreSQL monitoring applies. Watch connection pool utilization and query latency on the `chunks` table.

---

## VectorDB (legacy alias)

The `VectorDB` class in `vector_db.py` is a backward-compatible alias for `SQLiteKBStore`. It emits a `DeprecationWarning` on instantiation. New code should use `create_kb_store(config)` or `SQLiteKBStore` directly.

```python
# Legacy (deprecated)
from autolangchat.db.kb_sqlite import SQLiteKBStore as VectorDB
db = VectorDB("knowledge_base.db")

# Preferred
from autolangchat.db import create_kb_store
db = create_kb_store(config)
```

### Database Schema

| Table        | SQLite                                                  | PostgreSQL                                      |
| ------------ | ------------------------------------------------------- | ----------------------------------------------- |
| `documents`  | Full documents with metadata (source, topic, URL, date) | Same columns                                    |
| `chunks`     | Text chunks with position info                          | Same columns + `content_tsv` generated column   |
| `vec_chunks` | Vector embeddings (virtual table via `sqlite-vec`)      | `embedding vector(N)` column on `chunks` table  |
| Indexes      | `sqlite-vec` cosine index, FTS5                         | HNSW (`vector_cosine_ops`), GIN (`content_tsv`) |

### Embedding sets

Vectors are only comparable with vectors of the same model, so the knowledge base keeps one **embedding set** per
configured `(provider id, embedding model)` pair, each with its own vectors, width and status. With
`AUTOCHAT_KB_EMBEDDING_SETS_ENABLED=true` the sets are synchronized at startup; ingestion and search still use the
single column above until they become set-aware.

| Table                      | Content                                                                                               |
| -------------------------- | ----------------------------------------------------------------------------------------------------- |
| `embedding_sets`           | One row per set: provider id, model id, dimensions, status, error, preprocessing fingerprint          |
| `embedding_set_chunks`     | Each chunk's status in each set (`pending`, `embedded`, `failed` with an attempt count and the error) |
| `embedding_set_migrations` | One-time migrations done (the import of the original column), kept when sets are dropped              |
| `kb_vectors_<set id>`      | The set's vectors: a `vector(N)` table with an HNSW index (PostgreSQL), a `vec0` table (SQLite)       |

- **One table per set**, because a vector column has a fixed width. Set ids are never reused, so neither are table
  names. PostgreSQL indexes up to 2000 dimensions as `vector` and up to 4000 as `halfvec` (an expression index);
  wider sets are searched without an index (a warning is logged).
- **Status lifecycle**: `building` → `ready` | `degraded` | `failed` | `orphaned`; only `ready` and `degraded` (some
  chunks failed and wait for a retry) sets are searchable. A set whose model left the configuration is `orphaned`: kept,
  never searched, deleted only explicitly, and rebuilt if its model comes back.
- **Deleting or editing a document** removes its chunks' vectors and statuses from every set (foreign keys on
  PostgreSQL, triggers on SQLite). A vector computed for a chunk that was deleted or edited during the request is
  discarded.
- **Migration**: the vectors of the original column are imported once into the set of `KB_EMBEDDING_MODEL`
  (`LegacyEmbeddingImporter`); chunks without a vector, or with the all-zero placeholder a failed embedding left, stay
  `pending`. The column has no model name, so do not change
  `KB_EMBEDDING_MODEL` in the deployment that introduces embedding sets. The first synchronization records the import
  (done or declined), so dropping every set later never imports the column again.

#### Synchronization

At startup (in the background: startup and chat never wait for it) and on `kb embedding-sets sync`, one runner
migrates the original column, reconciles and builds. The runner holds a PostgreSQL advisory lock (on a connection of
its own, outside the knowledge base's pool, and keyed by the knowledge base's schema), so with several replicas only one
builds and the others skip. On SQLite
the lock is a file next to the database (`<database>.build-lock`), shared by the app and the CLI.

| Stored set vs configuration              | What happens                                                                         |
| ---------------------------------------- | ------------------------------------------------------------------------------------ |
| no set for a model                       | a set is created and built                                                           |
| configured, same settings                | caught up: chunks it does not hold yet are embedded (a `ready` set stays searchable) |
| configured, `failed`                     | rebuilt                                                                              |
| `orphaned`, configured                   | revived: rebuilt, keeping the vectors it still holds                                 |
| no longer configured                     | `orphaned` and kept; only `drop` deletes it                                          |
| configured, other width or preprocessing | `failed` with an error: drop it to rebuild it                                        |

Preprocessing is the model's `document_prefix`, `max_input_tokens` and `request_dimensions`: changing one changes
every document vector.

A build embeds pending chunks `batch_size` at a time (one request per batch, throttled by the model's
`max_batches_per_minute`), retries throttling, timeouts and server errors with exponential backoff, and retries a
failing batch chunk by chunk so one bad chunk does not fail its neighbours. A failed chunk gets
`AUTOCHAT_KB_EMBEDDING_BUILD_MAX_ATTEMPTS` passes per build. Progress is stored per chunk, so a restart resumes the
build. The outcome is `ready` (every chunk embedded), `degraded` (some failed; the next build retries them) or
`failed` (nothing could be embedded, a configuration error such as a wrong `dimensions`, or rejected credentials, which
fail the set after one request). Five failed batches in a
row (the provider is down) stop the build early. Progress is logged every
`AUTOCHAT_KB_EMBEDDING_BUILD_PROGRESS_INTERVAL` seconds (embedded/total, failures, ETA).

**Admin API.** `GET {chat}/admin/kb/embedding-sets` lists every set: status, error, whether it is searchable,
configured and the primary (`KB_EMBEDDING_MODEL`) one, chunk counts, and the live progress (`build`) of the set being
built. `DELETE {chat}/admin/kb/embedding-sets/{provider_id}/{model_id}` deletes an `orphaned` or `failed` set and its
vectors (`?force=true` for any other); it answers `409` while a build runs.

**CLI.** Pre-build sets before a deploy, check them, or delete one:

```bash
python -m autolangchat.commands.kb embedding-sets sync     # exit code 0 when every configured model's set is ready
python -m autolangchat.commands.kb embedding-sets status
python -m autolangchat.commands.kb embedding-sets drop local:e5-large-v2 [--force]
```

---

## YAML Knowledge Base Configuration

For repeatable builds, define sources in a YAML file:

```yaml
# kb_sources.yaml
sources:
  - url: "https://docs.example.com/tutorial"
    source: "tutorial"
    topic: "getting-started"
    max_depth: 2

  - url: "https://docs.example.com/reference"
    source: "reference"
    topic: "api"
    max_depth: 1
```

```python
pipeline.build_from_yaml("kb_sources.yaml")
```

---

## Hybrid Search (RAG + Tool Calling)

You can combine RAG context injection with tool calling:

- **RAG** automatically injects relevant chunks into the system prompt before each LLM call
- **Tool calling** lets the AI explicitly query the KB via a `/knowledge/search` endpoint

This hybrid approach gives both reliability (RAG always provides context) and transparency (explicit tool calls visible in the UI).

See `examples/fastAPI/app_rag.py` for a complete hybrid search example.

---

## REST Semantic Search Endpoint

When RAG is enabled (`ENABLE_RAG=true`), the plugin exposes:

```http
POST /chat/knowledge/search
Content-Type: application/json

{
  "query": "how do I authenticate?",
  "limit": 5,
  "min_score": 0.7,
  "filters": {
    "source": "docs",
    "topic": "auth"
  }
}
```

---

## See Also

- [Architecture](architecture.md) — how RAG fits in the overall system
- [Token Management](token-management.md) — handling large KB results
- `examples/fastAPI/app_rag.py` — complete RAG example
- `docs/kb-architecture-diagrams.html` — visual comparison of RAG vs Tool Calling vs Hybrid
