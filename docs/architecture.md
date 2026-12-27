# Architecture

Curio is one Python package (`src/curio`) run as three kinds of process that share one Postgres database. Decisions behind this design are in [`docs/adr/`](adr/).

## Processes

```
Nuvio / browser ──HTTP──▶ api (N uvicorn workers) ──┐
                                                    ├──▶ Postgres 16 + pgvector
                          worker (M processes) ─────┘
                          migrate (one-shot, before api/worker start)
```

- **api**: stateless FastAPI app (`uvicorn --factory curio.api.app:create_app`). Any number of uvicorn workers and containers can run, because no state that matters lives in the process (each holds one `LISTEN` connection and its own stream counters, see [Background jobs](#background-jobs)). Set the count with `API_WORKERS`. Uvicorn's own `--workers` manager (0.30+) restarts crashed workers, so gunicorn isn't needed. To scale across machines instead, set `API_WORKERS=1` and run more api containers.
- **worker**: background processes (`python -m curio.worker`) that claim and run jobs from the Postgres queue (see [Background jobs](#background-jobs)). Each logs a DB heartbeat and exits cleanly on SIGTERM. Set the count with `WORKER_REPLICAS` or `--scale worker=N`.
- **migrate**: applies schema migrations and exits. api and worker start only after it succeeds.

Catalog requests from Nuvio are served from stored rows only. LLM calls happen in workers, never on the request path.

Title embeddings come from a local model (`embeddinggemma-300m` on ONNX Runtime) run in the worker, not from an API, so they need no user key and never pause a job on one ([ADR 0011](adr/0011-local-embedding-model.md)). `clients/embeddings.py` holds a registry of pinned models keyed by the `EMBEDDING_MODEL` setting (validated at startup). The first process that embeds downloads the model's files from a pinned Hugging Face revision into `EMBEDDING_CACHE_DIR` (a compose volume shared by the worker replicas), checks each file's sha256, and holds a file lock while it does, so concurrent workers download once. The model loads lazily, once per process, and only in processes that embed; a loaded model adds about 0.9 GB, rising to about 1.9 GB while it runs full 512-token batches. Inference runs in a thread (`asyncio.to_thread`) so lease heartbeats keep running, with `EMBEDDING_THREADS` (default 4) ONNX Runtime threads. Titles are embedded with the document prompt, prompt and mood text with the query prompt.

The embedded text is genres, keywords, director/creator and the overview, without the name or year (`services/media.py::embedding_text`). `media_items.embedding_model` stores the model and text version of each vector (for example `embeddinggemma-300m/text-v1`, from `embedding_version`). A row whose version differs from the configured one counts as missing and is re-embedded lazily, so changing the model or bumping `EMBEDDING_TEXT_VERSION` re-embeds the cache without a migration. A refresh that changes an input of the text clears the vector.

## Layers and import rules

```
curio/api/routers  →  curio/services  →  curio/repositories  →  Postgres
                             ↓
                       curio/clients  →  external HTTP APIs
```

| Package | Role | May import |
| --- | --- | --- |
| `api/routers` | HTTP shape: parse, validate, call a service, format the response | `services`, `api/deps`, `api/schemas` |
| `api/schemas` | Pydantic request and response models, one module per domain (`<domain>.py`). Never expose ORM models or secret fields | `pydantic`, domain enums |
| `services` | Business logic | `repositories`, `clients` |
| `repositories` | All database queries. Functions take an `AsyncSession` as their first argument | `sqlalchemy` + `db/models` |
| `clients` | External HTTP (TMDB, Letterboxd RSS, Simkl, LLMs) and the local embedding model | `httpx`; `clients/embeddings.py` also `onnxruntime`, `tokenizers` and `numpy`. Never the DB |
| `worker` | Long-running jobs | `services` |
| `db` | Engine, session factory, declarative models, and Alembic migrations | |
| `recipes` | The recipe schema (ADR 0008) and its rules, such as default pool shares. Pure: no database or HTTP, so every layer may import it | `pydantic` |

Rules:
- Only `repositories` contain database queries. The exception is Alembic migrations.
- `clients` never touch the database. Services fetch with a client, then save with a repository.
- The local embedder is a client because it plays the same role as an embeddings API: it turns text into vectors and knows nothing about the database. It is the only client that runs a model in-process, so it alone may import `onnxruntime`, `tokenizers` and `numpy`, and it imports the first two only when it loads the model.
- Public addon routes (`api/routers/addon.py`; unauthenticated, CORS `*`) and authenticated control-plane routes (`api/routers/control.py`, under `/api`) are separate routers so auth and CORS policy apply per router.
- No module-level DB state. `create_app()` builds the app; the lifespan creates an `AsyncEngine` and `async_sessionmaker` and stores them on `app.state`. Routes get a session through the `get_session` dependency (`api/deps.py`), which commits on success and rolls back on error. Code that needs an explicit transaction uses `session.begin_nested()` or a fresh session, never `session.commit()` inside a repository; inside the test fixture's outer transaction that becomes a savepoint, so test isolation still holds.
- ORM models never reach an HTTP response; every `/api/*` route declares explicit Pydantic request/response models in `src/curio/api/schemas/<domain>.py` (request and response for a domain in one file), mapped explicitly from repository/service results. Display queries never select `encrypted_key`, and no API key value or ciphertext field may appear in response schemas.

## Names in code

[`GLOSSARY.md`](../GLOSSARY.md) defines the words used in the UI, docs, issues and code. Code uses the same terms, with "preset" and "slot" as the short forms:

| Glossary term | In code |
| --- | --- |
| Catalog preset ("preset") | `CatalogPreset`, table `catalog_presets`, column `preset_id`, routes `/api/presets` |
| Catalog slot ("slot") | `CatalogSlot`, table `catalog_slots`, column `slot_id`, routes `/api/slots`; IDs such as `curio_movie_1` are what addon apps request and never change |
| Preset titles | `PresetTitle`, table `preset_titles`, route `/api/presets/{id}/titles` |
| Rank | `preset_titles.rank` |
| My history, Inspiration, Pick list | source roles `self`, `taste`, `pick_list` |
| Match options | `import_issues.candidate_matches` (not renamed) |

New code uses the glossary terms (for example `pool` for the titles gathered before picking) and never uses "candidates" for a new concept.

## Data ownership

- **Shared** data is the same for everyone and is cached once: title metadata from TMDB, and public taste sources (a diary RSS feed is fetched once, even if several users follow it).
- **Per-user** data belongs to one user: settings and encrypted API keys, the Simkl connection and its sealed tokens, presets, slot assignments, the user's role for each source, watch history, vetoes, and generated catalogs. Sources built from an uploaded export are per-user too: they have an `owner_user_id`, and nobody else can see or subscribe to them ([ADR 0009](adr/0009-source-ownership-and-history-provenance.md)). Every per-user table carries `user_id` (part of the primary key on natural-key tables, or an indexed foreign key on UUID/identity-keyed tables such as `jobs`, `runs`, `run_events`, `served_titles`, `source_uploads`, `simkl_oauth_states`, and `simkl_revocations`), and every per-user repository function takes `user_id` as a required argument (#2).

## Migrations

Schema definitions live in SQLAlchemy 2.0 `Mapped[...]` models under `src/curio/db/models/`. Alembic configuration (`src/curio/db/alembic.ini`) and revisions (`src/curio/db/alembic/versions/`) live inside the package so the Docker image includes them. Run them with `alembic -c src/curio/db/alembic.ini upgrade head` (the compose `migrate` service does this). The app never migrates on startup.

`env.py` runs migrations asynchronously and takes a session-level `pg_advisory_lock`, so concurrent runs serialise. Re-running is a no-op, and `alembic check` in CI verifies that models and revisions agree. Existing databases created by the earlier SQL runner can be marked at the initial revision once with `alembic -c src/curio/db/alembic.ini stamp head`.

## Background jobs
The queue is the `jobs` table; there is no Redis. A job belongs to a user, usually to a preset, and has a `job_kind`, an optional JSON `payload` (never API keys), a `run_at` time and the `required_keys` it needs.
**States.** `queued` → `running` → `succeeded` | `failed`. A job can also be `paused` (waiting for a key) or `cancelled`. Partial unique indexes allow at most one `queued`, `running`, or `paused` job per `(user_id, preset_id, job_kind)` (`uq_jobs_active_preset_kind`), per user for `simkl_sync` (`uq_jobs_active_simkl_sync`), and per user for `lb_import` (`uq_jobs_active_lb_import`), so the database rejects duplicates.
**Claiming and leases.** A worker claims a job with `SELECT ... FOR UPDATE SKIP LOCKED`. A job is claimable when it is `queued` and due, or `running` with an expired lease. The claim sets `claimed_by` and `lease_expires_at` (`JOB_LEASE_SECONDS`, default 120) and counts one attempt. While the job runs, a background task renews the lease every third of the lease length on its own short session. If a worker dies, the lease expires and another worker reclaims the job: it marks the old run `failed` ("Worker stopped responding.") and runs the job again, or fails the job and runs `on_terminal_failure` cleanup (such as deleting an orphaned `lb_import` upload or `simkl_revocations` token) if it is out of attempts. Every worker-side write (finish, lease renewal, pause, step emission) is fenced on `status = 'running' AND claimed_by = <this worker>`, so a worker that lost its job cannot overwrite the new owner. Handlers defer commits of per-user work to `_execute_job` so outputs commit atomically with `finish_job` or roll back if ownership is lost; failure cleanup (`on_failure`, `on_terminal_failure`, key pausing) is likewise gated on ownership.
**Runs.** Each attempt gets its own `runs` row (`attempt`, pipeline, trigger, status, latency) and its own `run_events`. The UI shows the latest run.
**Retries.** An unexpected failure or transient rate limit (`TmdbRateLimitError`, HTTP 429) requeues the job with a backoff of 10 s × attempt until `max_attempts` (3), then marks it `failed`. Run errors, `jobs.last_error` and event messages are shown in the browser, so only messages from an allow-list of exception types (TMDB errors, missing or paused keys, embedding model errors) are stored. Any other error is stored as "Unexpected error (<Class>). See worker logs." and logged in full.
**Pause and resume (ADR 0002 §5, ADR 0008 §8).** A TMDB 401 (`TmdbAuthError`), `SimklAuthError`, or missing key (`KeyNotFoundError`) pauses the key, the user's `queued` jobs that need that key, and the current job; transient TMDB 429 rate limits retry with backoff without pausing a valid key. The current job's attempt is handed back, so a pause doesn't count against `max_attempts`. Other `running` jobs pause themselves if they hit the same error. Enqueueing a job whose key is paused is rejected (409). Settings derives `jobs_paused_reason` from `user_api_keys`; replacing the key resumes the paused jobs, and deleting a paused key cancels its paused jobs (and discards any paused `lb_import` upload). Simkl is the one "key" that isn't a pasted API key: `KeyType.SIMKL` pauses on `simkl_connections.needs_reconnect`, and connecting again resumes the paused jobs ([ADR 0010](adr/0010-simkl-connection-and-revocation.md)).
**Job kinds.** `JOB_REGISTRY` in `services/jobs.py` maps a `job_kind` to a `JobSpec`: pipeline name, required key types, an async handler that receives a `JobContext` (session, session factory, settings, rate limiter, job, run, `emit_step`), the success message, and optional `on_failure` / `on_terminal_failure` hooks. A new kind adds a handler and a registry entry, and extends the `jobs_job_kind_check` constraint in a migration. A job with an unregistered kind fails with a clear message. `regenerate` runs the `starter` pipeline, `lb_import` imports an uploaded Letterboxd export (see [Sources and import](#sources-and-import)), and `simkl_sync` and `simkl_revoke` run the Simkl connection (see [Simkl](#simkl)). A handler raises `PermanentJobError` for a failure that retrying can't fix (an invalid upload): the job fails at once and the message is shown to the user.
**Progress.** The handler calls `emit_step`, which opens its own short-lived session, verifies job ownership (`is_job_owned`, raising `LeaseLostError` if the lease was lost), writes a `run_events` row, sends `pg_notify('job_events', '{"job_id", "event_id", "status"}')` and commits only that short-lived session (never the handler's main session). There is one constant channel. Each API process holds a single `JobEventHub` (`api/job_events.py`): one non-pooled connection that `LISTEN`s on `job_events` and wakes the SSE streams subscribed to that job id. It reconnects with backoff and wakes every subscriber when it does. A wake-up carries no data the stream trusts: the stream re-reads `run_events` after its last event id. This works with any number of API processes.
**SSE** (`GET /api/jobs/{id}/events`). The route authenticates and looks up the job on a short session, closes it, then streams, so an open stream holds no pooled database connection. Each step event carries `id: <run_event id>` and the route honours `Last-Event-ID`. A user may hold `SSE_MAX_STREAMS_PER_USER` (5) streams per API process (429 beyond that), and a stream ends after `SSE_MAX_STREAM_SECONDS` (1800); the browser then reconnects. A keepalive comment is sent every 15 s.

## Sources and import
A **source** is a typed input to taste (ADR 0003): a public diary RSS feed (`lb_diary_rss`), or a profile or list export (`lb_profile_csv`, `lb_list_csv`). Users subscribe to sources with a role: `self` (My history), `taste` (Inspiration) or `pick_list` (Pick list; `candidates` before migration `0011`). Ratings are stored on Curio's 0-10 scale everywhere (Letterboxd stars x 2, converted when parsed). A Simkl connection is a fourth kind (`simkl`, owned by the user, see [Simkl](#simkl)); Simkl's 1-10 ratings are stored as they are.

**Ownership (ADR 0009).** Public sources have no owner, are keyed by feed, and are shared. Export sources have `owner_user_id` and are keyed by `(kind, owner, file)`, never by the username inside the file. Only the owner can see, change, refresh or delete an owned source (404 for anyone else), and removing one deletes it.

**Letterboxd RSS needs no TMDB key.** Feeds carry TMDB IDs, so the API (adding or refreshing a source) and the worker (polling) store `media_items` stubs with the feed's names and years, plus the source items. Stubs are hydrated later by the normal pipelines. A feed response is capped at 5 MB, streamed, and redirects must stay on `letterboxd.com`. The worker loop polls public RSS sources that have a subscriber and whose `next_refresh_at` has passed, up to 3 per iteration, so jobs are not starved. A poller claims a source with `SELECT ... FOR UPDATE SKIP LOCKED`, sets `next_refresh_at` to now plus `RSS_REFRESH_INTERVAL_HOURS` (default 6) and commits before fetching, so concurrent workers take different sources and a failing feed is retried after the interval. A failure is written to `sources.last_error` on its own session so the rollback of the ingest doesn't discard it. A manual refresh also sets `next_refresh_at`.

**ZIP import is a worker job.** Matching export rows needs the user's TMDB key, which only workers can decrypt (ADR 0002). `POST /api/sources/import-zip` reads the upload in chunks (413 over 50 MB), stores it in `source_uploads`, enqueues an `lb_import` job (`{upload_id, role}`) and returns 202 with the job. It answers 422 when no TMDB key exists and 409 when the key is paused or the user already has an import queued or running. The handler parses the ZIP (at most 1000 members, 20 MB per entry and 200 MB in total, counted from the bytes read; `deleted/`, `orphaned/`, and `__MACOSX/` are ignored), matches each distinct title and year against TMDB (movies first, TV only when there is no confident movie match), writes unhydrated `media_items` stubs (matching Simkl and RSS; the normal pipelines hydrate them later), and replaces the user's export sources: titles that left the export are removed along with their ratings. Rows that match below 0.85 confidence, or tie, become import issues. Resolutions the user made earlier are applied again. The upload is deleted with the import's writes, or when the job fails for good; a paused job keeps it. The Starlette multipart parser has already received the body when the route runs, so run a reverse proxy that caps request bodies (for example `client_max_body_size 55m`) in front of the API.

**Import issues.** Resolving an issue needs no TMDB call: the API stores a stub from the chosen candidate (or the row's own title and year) and the source item.

**Watch history provenance.** `watch_history.source_id` names the primary source that wrote a row (null: manual). `resync_watch_history(user)` makes a user's non-manual history match their `self` sources from stored items, with no network: for each scope (`movie`, `series`), `self` sources are ordered by explicit `user_source_priorities` and then default live-over-static kind order (`simkl > lb_diary_rss > lb_profile_csv > lb_list_csv`). Overlapping titles merge cleanly: the primary owner sets `source_id`, `source`, and `status`, the highest-priority non-null `rating` wins, and the latest non-null `watched_at` wins; manual rows (`source_id IS NULL`) are never touched. It runs after every ingest, import, role change, priority reorder, unsubscribe and issue resolution. Within a source, `ratings.csv` outranks diary ratings, and the latest diary entry outranks earlier ones.

## Simkl
A user connects their own Simkl account (AUTH V2, authorization code with PKCE) and a worker syncs it into an owned `simkl` source ([ADR 0010](adr/0010-simkl-connection-and-revocation.md)). The API holds only the public key, so it can seal the tokens but never read them.
- **Connect.** `POST /api/simkl/connect` stores a hashed `state`, the session hash and a PKCE verifier in `simkl_oauth_states` (10 minutes) and returns Simkl's consent URL. `GET /api/simkl/callback` is the browser redirect. It needs the same session cookie, consumes the state in one `DELETE ... RETURNING`, checks `iss == https://simkl.com`, exchanges the code once, seals both tokens, and creates the source, a `self` subscription and a `simkl_sync` job. It always answers with a redirect to `/app/sources?simkl=connected|cancelled|error` and never puts a code or token in a URL. The redirect URI is `SIMKL_REDIRECT_URI` or `PUBLIC_BASE_URL` + `/api/simkl/callback`, never from the browser.
- **Sync (`simkl_sync`).** Refreshes the access token when it has a day or less left (without holding a row lock across the outbound HTTP refresh; the token update is fenced on `grant_id` and prior refresh ciphertext), reads `/sync/activities`, then pulls everything on the first run and only the moved buckets after that, with `date_from` = the saved snapshot's `all`. `rated_at` moving triggers the ratings delta, `removed_from_list` an `ids_only` diff. Items go to `source_items` (`watched`, `watching`, `dropped`, and `watchlist` for `plantowatch`; on hold is skipped; ratings stay on Simkl's 1-10) and only `resync_watch_history` writes watch history (ignoring `watchlist`), so ADR 0009 applies and dropped series become anti-taste. The snapshot is saved in the transaction that commits the items, and `last_error` goes to the connection and the source on a separate session (only when the connection's `grant_id` still matches). Titles without a TMDB ID are skipped and counted. Nothing polls Simkl on a timer.
- **Rejected grants.** `invalid_grant` on refresh, or a 401 that survives one refresh, pauses the job with `KeyType.SIMKL` and sets `needs_reconnect`, and the UI asks the user to reconnect. A wrong client secret fails the job without asking the user to reconnect.
- **Disconnect.** `DELETE /api/simkl/connection` drops the source, its items and the history it wrote at once, cancels any active `simkl_sync` jobs, and moves the sealed refresh token to `simkl_revocations`. A `simkl_revoke` job (payload: the row id) revokes it at Simkl, deletes the row, and discards it after the last failed attempt. Connecting again revokes the replaced grant the same way, assigns a fresh `grant_id`, and cancels any running sync on the old grant. The generic source routes refuse to change or remove a Simkl source.
- **Routes.** `GET /api/simkl/connection` (status, and the sync job to follow), `POST /api/simkl/sync` (accepts optional `{"full": true}` to clear the activities snapshot for an on-demand full resync; 202 with the job; 404 not connected; 409 already running or needs reconnect). The decrypt audit lists every worker read of a Simkl token with key type `simkl`.
- **Limits.** Simkl allows 10 GET a second and a daily quota per user (500 on a free plan). A sync with no changes costs one request, and a daily-quota 429 fails the job without retrying.
- **Fixtures.** `tests/fixtures/simkl/` is derived from the docs until `scripts/record_simkl_fixtures.py` is run against a real account.
## Testing

- `tests/unit/`: no database or network.
- `tests/integration/`: real Postgres. Uses `TEST_DATABASE_URL` if set, otherwise a throwaway `pgvector/pgvector:pg16` container via testcontainers. Migrations run once per session. Each test's `session` fixture joins an `AsyncSession` to an outer transaction that is rolled back afterwards. The `client` fixture is an `httpx.AsyncClient` against the app with `get_session` overridden to use that session. Routes that commit are invisible to other connections under it, so tests that need real commits (SSE authentication, commit-before-respond) use `committed_client`, which doesn't override `get_session`.
- Outbound HTTP is mocked with `respx` (the `respx_mock` fixture). Real network is blocked by pytest-socket; only localhost and unix sockets are allowed. Postgres traffic goes through libpq, which pytest-socket does not intercept.
- `evals/`: live-LLM evals, marked `eval` and excluded by default. Run with `uv run pytest -m eval`.
- CI (`.github/workflows/ci.yml`) runs ruff and pytest on every push and PR against a pgvector service container.
