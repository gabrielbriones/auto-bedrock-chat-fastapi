# Admin API

The **Admin API** is the HTTP control plane for the human-in-the-loop
review workflow that backs the [Feedback Collection](feedback-collection)
feature and the knowledge base. It exposes two route groups under
`/admin/`, plus a capability probe used by the Dashboard UI:

- **Feedback Review** — `/admin/feedback/*` — list, inspect, decide on
  user-submitted 👍 / 👎 corrections.
- **KB Management** — `/admin/kb/documents/*` — list, inspect, edit, and
  delete KB documents (re-embeds on content change).
- **KB Source Ingestion** — `/admin/kb/sources/*` — trigger a web crawl or
  upload file content to populate the KB at runtime, and poll the
  in-progress run's status.
- **Token Usage Analytics** — `/admin/tokens/*` — query recorded
  per-turn token usage (see [Token Usage Tracking](token-usage-tracking)
  for how the underlying data gets recorded).
- **Skill Management** — `/admin/skills/*` — create, edit, enable/disable
  and delete admin-managed [skills](skills).
- **Capability probe** — `GET /admin/_capabilities` — tells the Chat UI
  whether the current caller is an admin; always 200.

The synthesis-control surface (`/admin/synthesis/*`) — status, full-batch
trigger, and per-entry trigger — is documented on the
[Feedback Synthesis](feedback-synthesis) page.

> **Security boundary:** hiding admin endpoints behind `admin_enabled` is
> a configuration switch, not a security boundary. Authorization is
> enforced on **every** admin request via the `AdminAuthorizer`. If you
> turn `admin_enabled` on without configuring an authorizer, every
> request is rejected with `403 not_admin` by default — see
> [Choosing an authorizer](#choosing-an-authorizer) below.

---

## Enabling

Set `AUTOCHAT_ADMIN_ENABLED=true` to register the `/admin/*` routes.
When disabled (the default), the routes are not mounted and clients get
a clean 404 — exactly the same shape as the SSO routes when SSO is off.

```bash
AUTOCHAT_ADMIN_ENABLED=true
# pick one authorizer (see below); without one, every request is 403
AUTOCHAT_ADMIN_VERIFICATION_ENDPOINT=https://identity.internal/api/v1/admin/check
# or
AUTOCHAT_ADMIN_REQUIRED_GROUPS=kb-admins,bedrock-reviewers
```

### Configuration reference

| Setting                       | Env var                                | Default | Description                                                                                                             |
| ----------------------------- | -------------------------------------- | ------- | ----------------------------------------------------------------------------------------------------------------------- |
| `admin_enabled`               | `AUTOCHAT_ADMIN_ENABLED`               | `False` | Master switch for the `/admin/*` route block.                                                                           |
| `admin_verification_endpoint` | `AUTOCHAT_ADMIN_VERIFICATION_ENDPOINT` | `None`  | URL the plugin POSTs identity to on every admin request. Relative paths resolve against `app_base_url`.                 |
| `admin_required_groups`       | `AUTOCHAT_ADMIN_REQUIRED_GROUPS`       | `[]`    | CSV of group names; user is admin if any of these appears in the SSO `groups` claim. Used only when no endpoint is set. |

---

## Authentication

The `require_admin` dependency tries **two identity sources** in order
on every request:

1. **SSO session cookie** — when `sso_enabled=True` and a valid
   `sso_session_token` cookie is present, the cookie identifies the
   caller. This is the path browsers use.
2. **`auth_verification_endpoint`** — when configured, the caller's
   `Authorization` / `X-API-Key` headers are forwarded to the endpoint
   and the JSON body returned is treated as the admin identity. This is
   the path non-SSO deployments use (Bearer / API key / Basic).

If neither resolves an identity, the request returns
`401 not_authenticated`. If an identity is resolved but the
`AdminAuthorizer` rejects it, the request returns `403 not_admin`.

### CSRF model

The `sso_session_token` cookie is set with `SameSite=lax` + `HttpOnly`,
which blocks the cookie from riding **cross-site** state-mutating
requests at the browser level — the classic CSRF vector. No custom
header check is layered on top: a constant header would only matter
when `SameSite` is weakened, but in that same configuration it's
trivially forgeable by JS once CORS is opened up, so it isn't a real
defense.

If a future deployment needs cross-site admin access (`SameSite=None` +
permissive CORS), it should layer a **per-session CSRF token** at that
point — a stateful token that's bound to the session cookie. A static
custom header would not help.

The header-forwarded path (Authorization / X-API-Key) is **not**
vulnerable to classic CSRF because browsers do not auto-attach those
headers on cross-site requests.

---

## Choosing an authorizer

The plugin ships three built-in `AdminAuthorizer` implementations and
resolves them in this order at construction time (highest wins):

1. Explicit `admin_authorizer=...` constructor argument (test stub or
   the Access Control task's custom impl).
2. `admin_verification_endpoint` is set → `RemoteAdminAuthorizer`.
3. `admin_required_groups` is non-empty → `SSOGroupAdminAuthorizer`.
4. Otherwise → `DenyAllAdminAuthorizer` (every request 403).

The decision is logged at INFO on plugin startup so operators can see
which path is active.

| Authorizer                | When to use                                                                                 | Pros                                                                                       | Cons                                                                                                  |
| ------------------------- | ------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------ | ----------------------------------------------------------------------------------------------------- |
| `RemoteAdminAuthorizer`   | You have a centralized identity service or an "is this user an admin?" service to call.     | Instant revocation (no caching — every request hits the endpoint). Single source of truth. | One HTTP call per admin request; endpoint outage = no admins can review (returns 403 on errors).      |
| `SSOGroupAdminAuthorizer` | Your IdP (Okta / Azure AD / Cognito / Keycloak) already returns group claims in SSO tokens. | Zero additional infrastructure; works the moment your IdP returns groups.                  | Group membership only refreshes on next SSO login; rotating an admin out requires a session re-issue. |
| `DenyAllAdminAuthorizer`  | Safe default when nothing else is configured.                                               | Misconfiguration manifests as 403, not "anyone can edit the KB."                           | Useless until you wire one of the above.                                                              |
| Custom (constructor arg)  | Access Control task / tests / "users with admin = true in our user table."                  | Full control; can layer caching, multi-factor checks, audit hooks.                         | You own it.                                                                                           |

### `admin_verification_endpoint` contract

The endpoint receives a `POST` with this body:

```json
{
  "user_id": "alice@example.com",
  "email": "alice@example.com",
  "groups": ["kb-admins", "engineering"],
  "claims": {
    "sub": "alice",
    "preferred_username": "alice@example.com",
    "groups": ["kb-admins", "engineering"]
  }
}
```

It must respond with `200 OK` and a JSON body containing
`{"is_admin": true|false}`. Anything else (non-2xx, network error,
malformed body) is treated as **deny** — the caller gets `403 not_admin`.

**Latency budget:** because there's no caching, every admin request
makes this call. Admin traffic is human-paced (a person clicking
through a dashboard, not a hot API path), so p99 around a few hundred
milliseconds is fine; treat it like a database lookup, not like a
synchronous part of a hot request path.

Minimal reference implementation:

```python
from fastapi import FastAPI

app = FastAPI()
ADMINS = {"alice@example.com", "bob@company.com"}

@app.post("/api/v1/admin/check")
async def check(body: dict) -> dict:
    return {"is_admin": body.get("email") in ADMINS}
```

---

## Endpoints

All endpoints sit under `/admin/`. Responses use a flat error envelope:

```json
{ "code": "not_found", "detail": "kb document foo not found" }
```

### Capability probe

| Method | Path                   | Description                                                                                                                           |
| ------ | ---------------------- | ------------------------------------------------------------------------------------------------------------------------------------- |
| GET    | `/admin/_capabilities` | Returns `{is_admin, anonymous, token_usage_enabled, kb_source_ingestion_enabled, skills_enabled}` — **always 200**, never 403 or 401. |

Response shape:

```json
{
  "is_admin": true,
  "anonymous": false,
  "token_usage_enabled": true,
  "kb_source_ingestion_enabled": true,
  "skills_enabled": true
}
```

| Field                         | Type    | Notes                                                                                                                                                                                                                                                                         |
| ----------------------------- | ------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `is_admin`                    | boolean | `true` when the caller is authenticated and authorised as an admin.                                                                                                                                                                                                           |
| `anonymous`                   | boolean | `true` when `require_tool_auth=false` — the escape hatch is unconditional; identity resolution is bypassed entirely.                                                                                                                                                          |
| `token_usage_enabled`         | boolean | `true` when a token-usage store is configured (`_token_usage_store is not None`), independent of admin/auth outcome. Used by the Admin Dashboard to hide the Token Usage nav item when no store is configured.                                                                |
| `kb_source_ingestion_enabled` | boolean | `true` when a KB store is configured (`_kb_store is not None`), independent of admin/auth outcome. Used by the Admin Dashboard to hide the KB Sources nav item when KB ingestion isn't set up (matches the condition under which `/admin/kb/sources/*` is registered at all). |

| `skills_enabled` | boolean | `true` when the skill store is configured and opened successfully (`_skill_store is not None`), independent of admin/auth outcome. Used by the Admin Dashboard to hide skill management when skills are unavailable (see [Skills](skills)). |

The Chat UI calls this endpoint on page load. If `is_admin=true` it
reveals the Dashboard button in the header; otherwise the button stays
hidden. If `admin_enabled=false` this route is not mounted at all,
returning a clean 404 — the button is not even rendered in that case.

The endpoint **never** returns 403 or 401 so the capability check is
transparent to non-admin users (the button simply stays hidden rather
than triggering a visible error).

### Feedback Review

| Method | Path                    | Description                                                 |
| ------ | ----------------------- | ----------------------------------------------------------- |
| GET    | `/admin/feedback`       | Filterable, paginated list. Returns `FeedbackListResponse`. |
| GET    | `/admin/feedback/stats` | Aggregate counts + `top_tags` + `oldest_pending_hours`.     |
| GET    | `/admin/feedback/{id}`  | Fetch one entry by UUID.                                    |
| PATCH  | `/admin/feedback/{id}`  | Approve / reject; server derives `reviewer_id` from auth.   |

Query parameters for `GET /admin/feedback`:

| Param            | Type                                       | Notes                                                 |
| ---------------- | ------------------------------------------ | ----------------------------------------------------- |
| `status`         | `pending_review` / `approved` / `rejected` | omit = no filter                                      |
| `rating`         | `positive` / `negative`                    |                                                       |
| `tags`           | CSV string                                 | Overlap match; blank entries dropped.                 |
| `has_correction` | `true` / `false`                           | Filter entries that include / lack `correction_text`. |
| `user_id`        | string                                     | Exact match.                                          |
| `date_from`      | ISO-8601                                   | Inclusive.                                            |
| `date_to`        | ISO-8601                                   | Exclusive (matches `created_at < date_to`).           |
| `limit`          | int, default 50, max 200                   | 422 on out-of-bounds.                                 |
| `offset`         | int, default 0                             | 422 on negative.                                      |

PATCH body (`extra='forbid'` — any extra field returns 422):

```json
{
  "review_status": "approved",
  "reviewer_tags": ["ipc", "computation"],
  "reviewer_comment": "Confirmed: IPC = instructions/cycles."
}
```

Tag validation: ≤32 chars, `[A-Za-z0-9_-]+`, deduplicated, ≤20 per
entry. `reviewer_id` and `reviewed_at` in the body are rejected as
`422` — both are derived by the server (the authenticated identity
becomes `reviewer_id`).

### KB Management

| Method | Path                                         | Description                                                     |
| ------ | -------------------------------------------- | --------------------------------------------------------------- |
| GET    | `/admin/kb/documents`                        | Filterable, paginated list. Returns `KBDocumentListResponse`.   |
| GET    | `/admin/kb/documents/{id}`                   | Fetch one document. `id` may contain slashes (URL-shaped IDs).  |
| PATCH  | `/admin/kb/documents/{id}`                   | Partial update. Re-embeds when `content` changes.               |
| DELETE | `/admin/kb/documents/{id}`                   | Hard-delete document + chunks. 204 on success.                  |
| POST   | `/admin/kb/documents/reset-credibility/{id}` | Reset `credibility_score` to `1.0` and clear `removal_flagged`. |

PATCH body (all fields optional; `extra='forbid'`):

```json
{
  "content": "...",
  "title": "...",
  "source": "...",
  "source_url": "...",
  "topic": "...",
  "date_published": "2026-01-01",
  "metadata": { "...": "..." },
  "tags": ["alpha", "beta"]
}
```

Concurrency: a per-document `asyncio.Lock` serializes concurrent PATCH

- DELETE for the **same** id so re-embedding doesn't race. Different
  documents update in parallel.

> **URL-shaped IDs:** Web-crawled documents use the source URL as the
> id (e.g. `https://fastapi.tiangolo.com/reference/templating/`).
> Percent-encode it when building the path:
> `/admin/kb/documents/https%3A%2F%2Ffastapi.tiangolo.com%2Freference%2Ftemplating%2F`.
> The route uses FastAPI's `:path` converter so the decoded slashes
> match.

#### Credibility reset

`POST /admin/kb/documents/reset-credibility/{id}` resets `credibility_score`
to `1.0` and clears `removal_flagged` for a specific document. Use this
to manually recover an article that was flagged by the credibility decay
task after you've determined it is still valid.

> If the document ID contains slashes (URL-shaped IDs from the web
> crawler), percent-encode it exactly as described in the **URL-shaped
> IDs** note above:
> `POST /admin/kb/documents/reset-credibility/https%3A%2F%2Fexample.com%2Fpath%2F`

```bash
curl -sS -b cookies.txt -X POST \
  'https://app.example.com/admin/kb/documents/reset-credibility/synthesis-ipc-computation-a1b2c3d4'
```

Response: the updated `KBDocument` with `credibility_score=1.0` and
`removal_flagged=false`.

| HTTP | `code`      | When                                          |
| ---- | ----------- | --------------------------------------------- |
| 200  | —           | Reset complete. Returns updated `KBDocument`. |
| 404  | `not_found` | No document with that ID exists.              |

The same per-document lock used by PATCH / DELETE is acquired for
this operation, so it is safe to call concurrently with other mutations
on the same document.

> For background on how articles become flagged and how credibility
> scoring works, see
> [Continuous Learning Loop — Effectiveness Tracking](continuous-learning-loop#effectiveness-tracking).

### KB Source Ingestion

| Method | Path                            | Description                                                                                            |
| ------ | ------------------------------- | ------------------------------------------------------------------------------------------------------ |
| POST   | `/admin/kb/sources/web`         | Trigger a background web crawl; indexes the crawled pages into the KB.                                 |
| POST   | `/admin/kb/sources/file`        | Trigger a background ingestion of uploaded file content into the KB.                                   |
| PUT    | `/admin/kb/sources/web/{name}`  | Delete `name`'s existing documents/chunks, then re-run a web crawl.                                    |
| PUT    | `/admin/kb/sources/file/{name}` | Delete `name`'s existing documents/chunks, then re-ingest uploaded files.                              |
| GET    | `/admin/kb/sources/status`      | Poll the single global ingestion run's state.                                                          |
| GET    | `/admin/kb/sources`             | Paginate distinct KB source names with type, document/chunk totals, and latest document creation time. |
| DELETE | `/admin/kb/sources/{source_id}` | Delete every document (and chunks) whose `source` matches the encoded ID.                              |

Both `POST` routes return **`202 Accepted`** immediately with a
`run_id` and `phase: "running"` — the crawl/ingest itself runs as a
background task. Poll `GET /admin/kb/sources/status` for completion;
it always reflects the **one** global run (see below), so there's no
need to pass `run_id` back in — it's only echoed for audit/log
correlation.

> **Single global run:** only one ingestion run may be in flight at a
> time — a second `POST` while one is running returns `409
kb_source_run_already_in_progress`. This is intentional: admins can
> see in the UI that a run is active and simply wait. There is no
> per-run history — `GET /admin/kb/sources/status` always reports the
> most recent run, resetting to `idle` on process restart.
>
> **Duplicate source names:** `POST` rejects a `name` that already has
> KB documents with `409 source_already_exists` — re-running the same
> source no longer silently creates a second, independent set of
> documents. Use `PUT /admin/kb/sources/{web,file}/{name}` to
> intentionally replace an existing source's documents/chunks.

`POST /admin/kb/sources/web` body:

```json
{
  "name": "ISS docs",
  "urls": ["https://example.com/docs/"],
  "topic": "ISS",
  "max_depth": 2,
  "max_pages": 100,
  "allowed_domains": ["example.com"],
  "exclude_patterns": ["/de/", "/es/"],
  "ingest_linked_files": false,
  "synthesize": false,
  "headers": { "Authorization": "Bearer ..." },
  "cookies": { "session_id": "..." }
}
```

| Field                 | Required | Notes                                                                                                                                                                                                                                                                                                                                                          |
| --------------------- | -------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `name`                | yes      | Used as the KB document `source`.                                                                                                                                                                                                                                                                                                                              |
| `urls`                | yes      | One or more start URLs; must be non-empty.                                                                                                                                                                                                                                                                                                                     |
| `topic`               | no       | Attached to every indexed document.                                                                                                                                                                                                                                                                                                                            |
| `max_depth`           | no       | Default `2`.                                                                                                                                                                                                                                                                                                                                                   |
| `max_pages`           | no       | Default `100`. Real cap on pages fetched per URL — the crawl stops early once reached.                                                                                                                                                                                                                                                                         |
| `allowed_domains`     | no       | Defaults to each URL's own hostname when omitted, so the crawl doesn't wander onto unrelated external sites.                                                                                                                                                                                                                                                   |
| `exclude_patterns`    | no       | URL substrings/paths to skip (e.g. translated pages).                                                                                                                                                                                                                                                                                                          |
| `ingest_linked_files` | no       | Default `false`. When `true`, linked PDFs discovered during the crawl are downloaded, text-extracted, and indexed as their own documents instead of being silently skipped; still subject to `max_pages`/`allowed_domains`/`exclude_patterns` and a per-file size cap. Other non-HTML formats are still skipped regardless.                                    |
| `synthesize`          | no       | Default `false`. When `true`, each page's content is run through the KB synthesizer (see [Feedback Synthesis](feedback-synthesis)) before chunking, indexing a concise, RAG-appropriate summary instead of the raw extracted text. Adds one LLM call per page; a per-page synthesis failure falls back to that page's raw content rather than failing the run. |
| `headers`             | no       | Extra request headers sent with every crawl request (e.g. a bearer token) — for pages gated behind auth.                                                                                                                                                                                                                                                       |
| `cookies`             | no       | Cookies sent with every crawl request (e.g. a session cookie).                                                                                                                                                                                                                                                                                                 |

`headers`/`cookies` are never echoed back in the status response or audit log.

`POST /admin/kb/sources/file` is a `multipart/form-data` request (not
JSON) — admins upload content directly since they don't have
filesystem access to the running service:

```bash
curl -sS -b cookies.txt -X POST \
  'https://app.example.com/admin/kb/sources/file' \
  -F 'name=Runbook' \
  -F 'topic=ops' \
  -F 'files=@notes.md;type=text/markdown'
```

| Field        | Required | Notes                                                                                                                                                                         |
| ------------ | -------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `name`       | yes      | Used as the KB document `source`.                                                                                                                                             |
| `topic`      | no       | Attached to every indexed document.                                                                                                                                           |
| `synthesize` | no       | Default `false`. Same opt-in synthesis behavior as the web route's `synthesize` field above, applied per uploaded file.                                                       |
| `files`      | yes      | One or more uploaded files. Each must decode as UTF-8 text, or be a `.pdf`/`application/pdf` upload (text is extracted from the PDF instead of UTF-8-decoding the raw bytes). |

Response shape (`POST` and `GET status` share it):

```json
{
  "run_id": "3fc33e6e-abdb-4420-ac37-ac21dc1251d2",
  "phase": "completed",
  "source_name": "ISS docs",
  "source_type": "web",
  "started_at": "2026-08-24T22:49:44.545048Z",
  "finished_at": "2026-08-24T22:50:12.001Z",
  "pages_crawled": 12,
  "pages_processed": 11,
  "files_processed": 0,
  "chunks_written": 47,
  "error": null,
  "errors": []
}
```

`PUT /admin/kb/sources/web/{name}` and
`PUT /admin/kb/sources/file/{name}` take the _same body_ as the
corresponding `POST` route minus `name` (taken from the path instead),
and return the same `202`/status response shape. Unlike `POST`, they
don't reject an existing source — that's the point: all of `name`'s
existing documents and chunks are deleted first (a no-op if `name` has
no documents yet), then the normal ingestion runs exactly like `POST`.
If ingestion fails partway after the delete, the old content is already
gone — there is no partial rollback. Emits a `kb.source.override` audit
record (start + complete) noting the prior document/chunk counts
removed. Subject to the same single-global-run lock as `POST` (`409
kb_source_run_already_in_progress`).

| Field             | Notes                                                                                                                                                                                                                      |
| ----------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `phase`           | `idle` / `running` / `completed` / `failed`.                                                                                                                                                                               |
| `pages_crawled`   | Web only — increments as pages are fetched, during the (potentially long) crawl phase before indexing starts.                                                                                                              |
| `pages_processed` | Web only — documents actually chunked/embedded/stored.                                                                                                                                                                     |
| `files_processed` | File-upload only.                                                                                                                                                                                                          |
| `chunks_written`  | Total chunks stored so far.                                                                                                                                                                                                |
| `error`           | Set only if the whole run crashed with an unhandled exception (`phase: "failed"`).                                                                                                                                         |
| `errors`          | Per-item failures (a page that failed to fetch, a file that failed to chunk/embed) that did **not** abort the run — a `"completed"` run with 0 results and a non-empty `errors` list means everything failed individually. |

| HTTP | `code`                              | When                                                                                                |
| ---- | ----------------------------------- | --------------------------------------------------------------------------------------------------- |
| 202  | —                                   | Run accepted; poll `GET .../status`.                                                                |
| 409  | `kb_source_run_already_in_progress` | Another run is already in flight.                                                                   |
| 422  | `no_files_uploaded`                 | `POST .../file` with zero files attached.                                                           |
| 422  | `invalid_file_encoding`             | An uploaded file isn't valid UTF-8 text and isn't a recognized PDF (e.g. an image or zip).          |
| 422  | `invalid_pdf_file`                  | An uploaded `.pdf` (or `application/pdf`) file is corrupted, encrypted, or has no extractable text. |
| 422  | `upload_too_large`                  | An upload exceeds the per-file (10MB) or aggregate (50MB) cap.                                      |
| 503  | `kb_source_ingestion_unavailable`   | The host app didn't wire an embedding client/model at startup.                                      |

`GET /admin/kb/sources` returns one row per distinct nonblank `source`
name across all KB documents, including offline `kb_populate()` and
feedback synthesis. Query parameters: `source_type=web|file|feedback`
(optional), `limit` (default 50, 1–200), and `offset` (default 0, ≥0).
Names sort by exact source name before pagination; `total` counts all
matching names before pagination. A type filter selects names having at
least one document of that type, but each returned row describes **all**
documents under the name (the same set a name-based DELETE removes):

```json
{
  "items": [
    {
      "source": "ISS docs",
      "source_type": "web",
      "document_count": 42,
      "chunk_count": 126,
      "last_created_at": "2026-10-06T11:00:00Z"
    },
    {
      "source": "Runbook",
      "source_type": "file",
      "document_count": 3,
      "chunk_count": 11,
      "last_created_at": "2026-10-05T09:00:00Z"
    }
  ],
  "total": 2,
  "limit": 50,
  "offset": 0
}
```

`source_type` is `null` when documents sharing a name have mixed or
unknown types. Legacy `local` metadata counts as `file`; untyped
synthesized documents whose source name is `feedback` count as
`feedback`. Other missing/unrecognized types remain unknown. Names with
only whitespace are excluded. `last_created_at` is the newest document
**creation** timestamp (nullable), not an update or ingestion-run time.
This response replaces the former bare array of `{source, count}` rows;
clients must read `items` and `document_count` instead.

`DELETE /admin/kb/sources/{source_id}` hard-deletes every document whose
`source` exactly matches the decoded source name, including its chunks,
vector entries, and full-text-search entries. Build `source_id` as `~`
followed by the lowercase hexadecimal bytes of the UTF-8 source name;
for example, `ISS docs/2026` becomes `~49535320646f63732f32303236`.
Encode **all** names this way, including `.` and `..` (which browsers
otherwise normalize as URL path segments). Empty, malformed, or non-UTF-8
IDs return `422 invalid_source_id`. The old `DELETE /admin/kb/sources?name=...`
endpoint was removed and has no compatibility alias. Sources are identified by
name rather than by `run_id` — completed runs aren't tracked once
`GET .../status` moves on, only the document rows they left behind are:

```json
{ "source": "ISS docs", "deleted": 42 }
```

| HTTP | `code`                              | When                                                               |
| ---- | ----------------------------------- | ------------------------------------------------------------------ |
| 200  | —                                   | Deleted; JSON body contains `source` and `deleted` document count. |
| 404  | `kb_source_not_found`               | No documents match `name`.                                         |
| 409  | `kb_source_run_already_in_progress` | Any ingestion/override is running or this source is being deleted. |
| 422  | `invalid_source_id`                 | Missing, empty or malformed UTF-8 hex source ID.                   |

Source deletion blocks new ingestion/override claims for all sources
until the delete finishes. It cannot proceed during _any_ ingestion,
since ingestion writes do not use the per-document locks and different
sources can share document IDs (web URL). These checks and the mutation locks
are in-process only; multi-worker deployments have no cross-worker
coordination guarantee. Successful deletes emit one `kb.source.delete`
audit event with `actor_user_id`, `target_id` (source name),
`deleted_count`, `chunks_deleted`, and `ts`.

### Token Usage Analytics

Registered only when a token-usage store is configured (see
[Token Usage Tracking](token-usage-tracking) for `AUTOCHAT_TOKEN_USAGE_*`
settings) — when `token_usage_enabled=false` or the backend failed to
open, these routes are not mounted and return a clean 404, mirroring the
Feedback/KB route groups above.

| Method | Path                        | Description                                                                                           |
| ------ | --------------------------- | ----------------------------------------------------------------------------------------------------- |
| GET    | `/admin/tokens/summary`     | Aggregate token usage per provider and model. Returns `TokenSummaryResponse`.                         |
| GET    | `/admin/tokens/by-user`     | Per-turn token usage rows for one user. Returns `TokenByUserResponse`.                                |
| GET    | `/admin/tokens/by-day`      | Aggregate token usage per UTC calendar day within a range. Returns `TokenByDayResponse`.              |
| GET    | `/admin/tokens/top-users`   | Top users ranked by combined (`input_tokens + output_tokens`) usage. Returns `TokenTopUsersResponse`. |
| GET    | `/admin/tokens/by-provider` | Aggregate token usage per provider. Returns `TokenByProviderResponse`.                                |

Query parameters:

| Endpoint                                    | Param         | Type                     | Notes                                       |
| ------------------------------------------- | ------------- | ------------------------ | ------------------------------------------- |
| `summary`, `by-user`, `by-day`, `top-users` | `provider_id` | string, optional         | Only count turns served by this provider.   |
| `by-user`                                   | `user_id`     | string, **required**     | Exact match. 422 if omitted.                |
| `by-user`                                   | `limit`       | int, default 50, max 200 | 422 on out-of-bounds.                       |
| `by-user`                                   | `offset`      | int, default 0           | 422 on negative.                            |
| `by-day`                                    | `start`       | ISO-8601, **required**   | Inclusive lower bound. 422 if omitted.      |
| `by-day`                                    | `end`         | ISO-8601, **required**   | Exclusive upper bound. 422 if omitted.      |
| `by-day`                                    | —             | —                        | 400 `invalid_date_range` if `end <= start`. |
| `top-users`                                 | `limit`       | int, default 10, max 100 | 422 on out-of-bounds.                       |

Day buckets in `by-day` are computed in **UTC**, enforced at query time by
each backend regardless of DB session timezone settings; `top-users`
excludes anonymous turns (no `user_id`) since there's no user identity
to rank.

Every row in all four responses also includes `cache_read_tokens` and
`cache_write_tokens` (summed for the aggregate routes): prompt tokens served
from / written to the model provider's prompt cache. Both are **subsets** of
`input_tokens`, which stays the total prompt-token count for the turn, so
uncached input is `input_tokens - cache_read_tokens - cache_write_tokens`
and the `top-users` ranking already accounts for cached tokens. Turns
recorded before these columns existed (or by providers that report no cache
usage) report `0`.

`summary` rows are grouped by `(provider_id, model_id)` and `by-user` rows carry
their turn's `provider_id`; both add a `provider_label`, resolved from the
provider configuration. The stored id is kept as-is, so rows of a provider that
has since been removed still render, with the raw id as their label. `by-provider`
returns one row per stored `provider_id` with the same token and cost fields as the
other aggregates (`provider_label` included). Cost fields are `null` for turns on
an unpriced model (for example a custom model missing from the pricing table),
never `0`; see [Token Usage Tracking](token-usage-tracking.md#pricing).

```bash
curl -sS -b cookies.txt \
  'https://app.example.com/admin/tokens/by-day?start=2026-01-01T00:00:00Z&end=2026-02-01T00:00:00Z'
```

```json
{
  "items": [
    {
      "date": "2026-01-15",
      "input_tokens": 1200,
      "output_tokens": 3400,
      "cache_read_tokens": 800,
      "cache_write_tokens": 150,
      "turn_count": 12
    }
  ]
}
```

### Skill Management

Registered only when `admin_enabled=true` **and** the skill store is configured (see [Skills](skills) for the
model, limits and `AUTOCHAT_SKILL*` settings). If the store is disabled after startup (for example because it
failed to open), the routes stay mounted but answer `503 skills_unavailable`.

| Method | Path                                        | Description                                                                                                          |
| ------ | ------------------------------------------- | -------------------------------------------------------------------------------------------------------------------- |
| GET    | `/admin/skills`                             | List all skills (enabled or not) **without** `instructions`. Returns `{items: [SkillSummary], limits: SkillLimits}`. |
| POST   | `/admin/skills`                             | Create a skill at revision 1. Returns `201` with the `Skill`. `409 skill_exists` if the name is taken.               |
| GET    | `/admin/skills/{name}`                      | One skill, including `instructions`.                                                                                 |
| PUT    | `/admin/skills/{name}`                      | Replace the whole content (`display_name`, `description`, `instructions`, `parameters`) as a new revision.           |
| PATCH  | `/admin/skills/{name}`                      | Change some content fields as a new revision. `expected_revision` is required.                                       |
| GET    | `/admin/skills/{name}/revisions`            | List revisions newest first: `{items: [{revision, updated_at, updated_by}]}` (no content).                           |
| GET    | `/admin/skills/{name}/revisions/{revision}` | The full content of one revision (`SkillRevision`). `404 not_found` if it is not stored.                             |
| POST   | `/admin/skills/{name}/rollback`             | Body `{revision, expected_revision?}`. Restores that revision's content as a new revision; returns the `Skill`.      |
| DELETE | `/admin/skills/{name}`                      | Permanently delete a skill and its history. Returns `204`.                                                           |
| POST   | `/admin/skills/{name}/enable`               | Enable a skill. Returns the `Skill` (revision unchanged).                                                            |
| POST   | `/admin/skills/{name}/disable`              | Disable a skill. Returns the `Skill` (revision unchanged).                                                           |

Behaviour worth knowing:

- Every `Skill`, `SkillSummary` and catalog entry carries `revision`: `1` on creation, incremented on every content
  write (`PUT`, `PATCH`, rollback). See [Skills — Versioning](skills#versioning).
- `PUT` is a **full replace**: omitted optional fields reset to their defaults. The body may not contain `name`, so
  a skill cannot be renamed. `enabled` and `created_at` are preserved; use the enable/disable routes to toggle
  availability. Without `expected_revision` the last write wins.
- `PATCH` changes only the content fields it sends (`null` means unchanged) and needs at least one of them.
- **Revision conflicts:** when `expected_revision` (on `PUT`, `PATCH` or rollback) differs from the stored revision,
  nothing is written and the response is `409` with the standard envelope plus the stored skill:

  ```json
  {
    "code": "revision_conflict",
    "detail": "Skill 'job-triage' is at revision 4, not 3",
    "current": { "name": "job-triage", "revision": 4, "instructions": "...", "...": "..." }
  }
  ```

- Rollback never rewrites history: rolling back to revision 1 from revision 3 creates revision 4.
- `limits` on the list response is `{skill_instructions_max_chars, skill_description_max_chars, skill_max_parameters}`.
- Request bodies reject unknown fields (`422`). Exceeding a configured limit (`skill_instructions_max_chars`,
  `skill_description_max_chars`, `skill_max_parameters`) returns `400 invalid_skill`, including on rollback.
- A name that cannot be a valid skill name is simply `404 not_found` in the path.
- `updated_by` records the admin's `user_id`; with `require_tool_auth=false` every caller is the anonymous admin
  (see [Anonymous admin escape hatch](#anonymous-admin-escape-hatch-development-only)).

The user-facing counterpart, `GET {chat_endpoint}/skills/catalog`, is **not** an admin route; see
[Skills — User catalog](skills#user-catalog).

```bash
curl -sS -X PATCH -H 'Content-Type: application/json' -b cookies.txt \
  https://app.example.com/chat/admin/skills/job-triage \
  -d '{"expected_revision": 3, "instructions": "Investigate job {{job_id}}."}'

curl -sS -X POST -H 'Content-Type: application/json' -b cookies.txt \
  https://app.example.com/chat/admin/skills/job-triage/rollback \
  -d '{"revision": 1, "expected_revision": 4}'
```

---

## Examples

### Listing pending feedback

```bash
curl -sS -b cookies.txt \
  'https://app.example.com/admin/feedback?status=pending_review&limit=10'
```

### Approving feedback with tags

```bash
curl -sS -b cookies.txt -X PATCH \
  -H 'Content-Type: application/json' \
  -d '{"review_status":"approved","reviewer_tags":["ipc","computation"],"reviewer_comment":"Verified."}' \
  'https://app.example.com/admin/feedback/8c0c3f0e-...'
```

### Editing a KB document (re-embeds on content change)

```bash
curl -sS -b cookies.txt -X PATCH \
  -H 'Content-Type: application/json' \
  -d '{"content":"IPC = instructions / cycles ...","tags":["ipc"]}' \
  'https://app.example.com/admin/kb/documents/https%3A%2F%2Ffastapi.tiangolo.com%2Freference%2Ftemplating%2F'
```

### Non-SSO (header-based) auth

```bash
curl -sS -H 'Authorization: Bearer eyJ...' \
  'https://app.example.com/admin/feedback/stats'
```

The plugin forwards the `Authorization` header to
`auth_verification_endpoint`; the endpoint's response body becomes the
admin identity passed to the authorizer.

---

## Error envelope

All admin errors share a single flat shape:

```json
{
  "code": "<machine_code>",
  "detail": "<human message>",
  "errors": [
    /* optional, per-field */
  ]
}
```

| HTTP | `code`                                                             | When                                                                                                                    |
| ---- | ------------------------------------------------------------------ | ----------------------------------------------------------------------------------------------------------------------- |
| 400  | `invalid_filters`                                                  | Bad date window, malformed query value.                                                                                 |
| 400  | `invalid_skill`                                                    | A skill write exceeds a configured limit (instructions / description length, parameter count).                          |
| 401  | `not_authenticated`                                                | No identity source resolved the caller.                                                                                 |
| 403  | `not_admin`                                                        | Identity resolved but `AdminAuthorizer` rejected it.                                                                    |
| 404  | `not_found` / `kb_source_not_found`                                | Target document id doesn't exist / no documents match a source name.                                                    |
| 409  | `invalid_status_transition`                                        | Feedback PATCH attempts a forbidden review-status transition.                                                           |
| 409  | `kb_source_run_already_in_progress`                                | Another KB source-ingestion run is already in flight, or the same source is being deleted.                              |
| 409  | `skill_exists`                                                     | `POST /admin/skills` with a name that is already taken.                                                                 |
| 409  | `revision_conflict`                                                | A skill write's `expected_revision` is stale; the body also carries the stored skill under `current`.                   |
| 422  | (validation error from FastAPI)                                    | Body / path / query failed Pydantic validation.                                                                         |
| 422  | `no_files_uploaded` / `invalid_file_encoding` / `invalid_pdf_file` | KB source file upload has no files, one isn't UTF-8 text (and isn't a recognized PDF), or a PDF is corrupted/encrypted. |
| 422  | `upload_too_large`                                                 | KB source file upload exceeds the per-file (10MB) or aggregate (50MB) cap.                                              |
| 503  | `kb_source_ingestion_unavailable`                                  | KB source-ingestion routes called without an embedding client/model wired.                                              |
| 503  | `skills_unavailable`                                               | A skill route was called but the skill store is unavailable (it failed to open at startup).                             |

---

## Audit logging

Every state-changing admin request emits a structured log line on the
`bedrock.audit` channel for the host application's log shipper to pick
up. Storage in a dedicated DB table is out of scope; a host that wants
persistence can attach a logging handler.

| Action                           | Where           | Payload                                                                                                   |
| -------------------------------- | --------------- | --------------------------------------------------------------------------------------------------------- |
| `feedback.review.update`         | PATCH feedback  | `actor_user_id`, `target_id`, full before/after `{status, tags, comment}`, `ts`                           |
| `kb.document.update`             | PATCH KB doc    | `actor_user_id`, `target_id`, `content_hash` before/after, `content_changed`, `ts`                        |
| `kb.document.delete`             | DELETE KB doc   | `actor_user_id`, `target_id`, before-hash + `{title, source, topic, tags}`, `ts`                          |
| `kb.source.delete`               | DELETE source   | `actor_user_id`, `target_id` (source), `deleted_count`, `chunks_deleted`, `ts`                            |
| `kb.source.populate`             | POST KB source  | `actor_user_id`, `target_id` (`run_id`), `source_name`, `source_type`, `phase` (`start`/`complete`), `ts` |
| `skill.create`                   | POST skill      | `actor_user_id`, `target_id` (skill name), `revision`, `enabled`, `ts`                                    |
| `skill.replace` / `skill.patch`  | PUT/PATCH skill | `actor_user_id`, `target_id` (skill name), `revision` (the new one), `ts`                                 |
| `skill.rollback`                 | POST rollback   | `actor_user_id`, `target_id` (skill name), `revision` (the new one), `restored_revision`, `ts`            |
| `skill.enable` / `skill.disable` | POST skill      | `actor_user_id`, `target_id` (skill name), `revision`, `ts`                                               |
| `skill.delete`                   | DELETE skill    | `actor_user_id`, `target_id` (skill name), `revision` (the last one), `ts`                                |

`content_hash` is SHA-256; full content is **not** logged so log lines
stay bounded. Skill audit records never include a skill's `instructions`, and
failed writes (validation errors, 404/409) are not audited.

---

## Anonymous admin escape hatch (development only)

When **`require_tool_auth=False`** (the default), every request to an
admin endpoint is accepted as an anonymous admin (`user_id="anonymous"`)
and the authorizer is **bypassed entirely** — regardless of whether
credentials or a resolvable identity are presented.
Every such request emits a `WARNING` on the `bedrock.audit` channel:

```
admin request accepted as anonymous because require_tool_auth=False
(method=PATCH path=/admin/feedback/...); do not use this combination
in production
```

This makes local development without SSO / verification-endpoint
ergonomic, but it is a foot-gun:

> ⚠️ **Production:** set `AUTOCHAT_REQUIRE_TOOL_AUTH=true` whenever
> `AUTOCHAT_ADMIN_ENABLED=true`. Otherwise any request to `/admin/*`
> with no identity becomes an unauthenticated admin. Hook the
> `"accepted as anonymous"` log line into your alerting.

---

## Out of scope (intentional)

- `POST /admin/kb/documents` (raw document creation) — content only enters
  the KB via the populate pipeline, the synthesizer (see
  [Feedback Synthesis](feedback-synthesis)), or `/admin/kb/sources/*` above.
- Scheduling/cron-based recurring re-crawls of a KB source.
- Rate limiting — operationally enforced upstream (Nginx / ALB).
- Persisting audit logs to a DB table — handled by the host app's log
  shipper.

---

## Related

- [Feedback Collection](feedback-collection) — the user-facing 👍 / 👎
  side; the admin API is the reviewer side of the same loop.
- [Feedback Synthesis](feedback-synthesis) — the
  `/admin/synthesis/*` routes that turn approved entries into KB articles.
- [Skills](skills) — the model, limits and user catalog behind the
  `/admin/skills/*` routes.
- [Authentication](authentication) — `auth_verification_endpoint`
  contract, used here as one of the two admin identity sources.
- [SSO](sso) — cookie-based identity, used here as the other admin
  identity source.
- [docs/plans/feedback-review-api.md](../plans/feedback-review-api.md)
  — design rationale and task plan for this surface.
