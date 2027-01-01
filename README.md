# TenantRAG

A multi-tenant RAG platform where each tenant uploads documents and queries them, can optionally fine-tune its own LoRA adapter, and is served from a shared base model. Built as a personal project to learn system design: multi-tenancy, queues and workers, fine-tuning, and model serving.

**Live demo:** [https://tenantrag.onrender.com/docs](https://tenantrag.onrender.com/docs) (Swagger UI; free instance, so the first request after idle takes about a minute). `/ingest` and `/query` need an API key, issued by the project owner.

## Why this project

- **ML:** embeddings, retrieval, LoRA fine-tuning, evaluation
- **Backend:** APIs, auth, queues, caching, databases
- **System design:** isolation, bottlenecks, failure handling, cost tradeoffs

The goal is a measurable claim, not a buzzword stack: one base model serving many tenant adapters, with real benchmark numbers (see [Results](#results)).

## Architecture (target)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/architecture.svg">
  <img alt="TenantRAG architecture" src="docs/architecture.svg">
</picture>

Solid boxes are built; dashed boxes are planned for Phases 3 to 5. API-key auth lives inside the FastAPI app (a dependency that resolves the key to a `tenant_id`). A small Go gateway now sits in front of FastAPI and handles request IDs, request logging and upstream timeouts; rate limits, edge checks and usage counters are added to it later (see [Gateway](#gateway-go)).

**Flows**
- **Query:** the gateway tags the request with an ID and proxies it -> the API resolves the API key to `tenant_id` -> query service retrieves tenant-filtered chunks -> model server answers with that tenant's adapter.
- **Ingest:** gateway proxies the upload -> upload stored -> job queued -> worker chunks and embeds -> vectors written with `tenant_id`.
- **Training:** job queued -> worker trains a LoRA adapter -> stored in the object store -> version registered in Postgres -> model server loads it on demand.

**What exists now:** Client -> Go gateway (request ID, logging, timeout) -> FastAPI (API-key auth) -> tenant-scoped pgvector (row-level security) -> LLM.

**Live demo:** [https://tenantrag.onrender.com/docs](https://tenantrag.onrender.com/docs) (free instance: sleeps after 15 minutes idle, first request takes about a minute to wake). Since Phase 2 the demo runs with authentication: `/ingest` and `/query` need an API key, and only `/health` is public. Keys are issued by the project owner. The live demo is not deployed behind the gateway yet; the gateway runs locally.

## Key design decisions

1. **Tenant isolation:** one shared collection with a `tenant_id` filter enforced in a single data-access layer, plus Postgres row-level security as a second layer. Cross-tenant leak tests are written early. Details in [Multi-tenancy](#multi-tenancy).
2. **One base model, many LoRA adapters** via vLLM multi-LoRA serving, instead of one model per tenant.
3. **Training jobs are asynchronous and idempotent**, modeled as a state machine (queued, running, succeeded/failed).
4. **Rate limits and usage counters** live at the gateway (the gateway exists; these are planned).
5. **Model server and training worker sit behind interfaces**, so development can use a small model or hosted API.

## Phases

| Phase | Scope | Status |
|---|---|---|
| 1 | Single-tenant RAG: `/ingest`, `/query`, eval set, Docker, Render deploy | Complete |
| 2 | Multi-tenancy: API-key auth, tenant-scoped data, row-level security, isolation tests | Complete (deployed) |
| 3 | Async ingestion: Redis queue, workers, basic observability | In progress (design done, see [phase3.md](phase3.md)) |
| 4 | Per-tenant LoRA fine-tuning: manual run first, then pipeline; RAG vs RAG + adapter | Planned |
| 5 | Serving and scale: multi-LoRA serving, rate limits, caching, load testing, write-up | Planned |
| Gateway (Go) | Part 1: `/health`, reverse proxy to `/ingest` and `/query`, request IDs, logging, upstream timeouts. Part 2: edge checks, rate limit, usage counters | Part 1 done (local); part 2 planned |

### Phase 1 checklist
- [x] Skeleton: FastAPI app, `/health`
- [x] Ingest: load, chunk, embed, store, `/ingest`
- [x] Query: embed question, top-k retrieval, LLM answer, `/query`
- [x] Eval: 20 Q/A pairs (15 answerable, 5 unanswerable), `run_eval.py`, baseline recorded (see [Results](#results))
- [x] Containerize: Dockerfile and Docker Compose with pgvector; `docker compose up` runs everything, config via env only (baseline eval reproduced inside Docker)
- [x] Deploy to Render (Docker web service, Supabase Postgres); `/ingest` and `/query` work on the live URL

### Phase 2 checklist
- [x] Data model: `tenants`, `api_keys` (hash only), `tenant_id` on `documents` and `chunks`; idempotent migration that moves existing rows to a `default` tenant
- [x] Tenant and key creation through a local script (no public endpoint)
- [x] API-key authentication on `/ingest` and `/query` (401 for missing, malformed, unknown or revoked keys; `/health` stays public)
- [x] Tenant-scoped data layer: every read and write goes through `db.py`, `retrieve.py` and `ingest.py` with a required `tenant_id`
- [x] Row-level security on `documents` and `chunks`, with the API connecting as a restricted role
- [x] Leak tests at the app level and the database level
- [x] Per-tenant eval: `default` tenant matches the Phase 1 baseline
- [x] Deploy: migrations out of app startup, restricted role on Supabase, leak tests passing against the deployed database, keys working on the live URL

### Phase 3 checklist
- [x] Full-stack `docker compose up --build` works with the restricted role (one-shot `setup` service)
- [x] Design: job states, `jobs` table, file storage, failure handling ([phase3.md](phase3.md))
- [ ] `jobs` table with row-level security (migration in `db.py`)
- [ ] Redis in Docker Compose
- [ ] `POST /ingest` returns 202 and a job ID; `GET /jobs/{id}` returns the status
- [ ] Worker: atomic write (document, chunks and status in one transaction), lease for dead workers, retries
- [ ] Tests: a job succeeds, a killed worker leaves no chunks, a tenant cannot see another tenant's jobs
- [ ] Decide where the worker runs on free Render

### Gateway checklist
- [x] Milestone 1: `GET /health`, port from `PORT`, JSON request logging (method, path, duration), graceful shutdown on Ctrl+C or SIGTERM
- [x] Milestone 2: reverse proxy for `POST /query` and `POST /ingest` to `BACKEND_URL`, a request ID on every request (forwarded to FastAPI, returned in the response, logged), upstream response timeout (504 on timeout, 502 on other upstream errors)
- [ ] Part 2 (after Phase 4): edge checks, per-tenant rate limit, usage counters, deploy behind Render

## Stack

| Concern | Choice |
|---|---|
| Gateway | Go standard library: `net/http`, `httputil.ReverseProxy`, `log/slog` |
| API | FastAPI (Python) |
| Vector store + metadata | Postgres + pgvector |
| Auth | API keys (SHA-256 hash stored), FastAPI dependency |
| Isolation | `tenant_id` filter + Postgres row-level security |
| Embeddings | Small model via ONNX (default `bge-small-en-v1.5`, 384-d) |
| LLM (Phase 1) | Hosted API (Groq) behind a single `generate()` function |
| Packaging | Docker + Docker Compose |
| Later phases | Redis queue, MinIO, PEFT/QLoRA, vLLM, Prometheus/Grafana, Locust or k6 |

## Multi-tenancy

**Isolation model.** One shared schema; `documents` and `chunks` both carry a NOT NULL, indexed `tenant_id`. Chunks carry it directly so a similarity search filters and applies RLS on one table with no join. Per-tenant tables or databases isolate more strongly but cost far more at scale.

**Two layers.** (1) The data layer (`db.py`, `retrieve.py`, `ingest.py`) always filters or tags by `tenant_id`; routes never build SQL. (2) Postgres row-level security enforces the same rule inside the database, so a forgotten filter in Python still cannot leak rows.

**API keys.** `trag_` + 32 random bytes (`secrets.token_urlsafe`), shown once. Only the SHA-256 hash and an 8-character prefix are stored. A fast hash is appropriate because keys are high-entropy; slow password hashes defend low-entropy passwords. A key is revoked once `revoked_at` is set, and revoked keys never match. Missing, malformed, unknown and revoked keys all return the same 401, so a caller cannot tell them apart. Tenants are created by a local script, not an endpoint, so there is no public way to create one.

**RLS setup.** Policies on `documents` and `chunks` compare `tenant_id` with the per-transaction setting `app.tenant_id` (`set_config(..., true)`, so the value cannot leak across pooled connections). No setting means zero rows (fail closed), and `WITH CHECK` blocks writing a row tagged for another tenant. The API connects as `tenantrag_app`: not a superuser, no BYPASSRLS, not the table owner, with only the grants it needs (select and insert on the two tenant tables, and read access to three columns of `api_keys` for the key lookup). `tenants` and `api_keys` also have RLS on, with a single policy that lets only the API's role read `api_keys` for the key lookup. Migrations run as the table owner through `ADMIN_DATABASE_URL`. RLS is silently skipped for table owners, superusers and BYPASSRLS roles (Supabase's default `postgres` role is one of these), so the restricted role is what makes the policies real.

**Leak tests** (`tests/test_leaks.py`, throwaway tenants that are deleted afterwards).
- *App level:* retrieval and `/query` return only the caller's chunks in both directions; the same question gives each tenant its own sources; searching for the other tenant's secret finds nothing; documents ingested through `/ingest` are invisible to the other tenant; retrieval without a tenant is refused.
- *Database level, as the restricted role:* the role is not superuser, BYPASSRLS or owner; no tenant set returns zero rows; a tenant context sees only its own rows; inserting a document or chunk for another tenant is rejected; writes without a tenant are rejected; the tenant setting does not carry into the next transaction; the role cannot read `tenants` or key metadata.
- They run against the local database by default and refuse any other host. For the post-deploy check, `LEAK_TESTS_ALLOW_REMOTE=1` opts in explicitly. All 14 pass both locally and against the deployed database.

**Known limits.**
- HNSW applies the tenant filter after the index search, so `hnsw.ef_search` is raised to 100 per query. Many tenants may need iterative scans (pgvector 0.8+) or partitioning.
- Foreign-key checks bypass RLS, so a chunk could reference another tenant's `document_id`. No write path accepts a document id from the caller, and a composite foreign key would close this.

## Run locally

Phase 2 needs two database logins (owner for migrations, restricted role for the API), so local setup has a few more steps than Phase 1.

```bash
cp .env.example .env                 # add your GROQ_API_KEY and the two database URLs below
docker compose up -d db              # Postgres + pgvector (published on host port 5433)
python -m scripts.setup_app_role     # runs the migration and creates the restricted role (prompts for its password, or reads APP_ROLE_PASSWORD)
python -m scripts.create_tenant "Acme Corp"      # prints an API key once; only its hash is stored
uvicorn app.main:app --reload
```

Environment (`.env`, never committed):

```
DATABASE_URL=postgresql://tenantrag_app:<app password>@localhost:5433/tenantrag
ADMIN_DATABASE_URL=postgresql://tenantrag:tenantrag@localhost:5433/tenantrag
GROQ_API_KEY=...
```

Use the API from the Swagger UI at `http://localhost:8000/docs` (click **Authorize** and paste the key), or with curl:

```bash
curl -H "Authorization: Bearer trag_..." -F "file=@data/docs/harbor_cli_guide.md" localhost:8000/ingest
curl -H "Authorization: Bearer trag_..." -H "Content-Type: application/json" \
     -d '{"question": "What is the default health check path?"}' localhost:8000/query
curl localhost:8000/health           # {"status":"ok"}  (public, no key)
```

Ingest one file at a time; ingesting the same file twice duplicates its chunks and skews retrieval scores. To add another key to a tenant use `python -m scripts.create_tenant "Acme Corp" --existing`. To revoke one, set `revoked_at` on its row in `api_keys` (the 8-character prefix identifies it).

The app only runs migrations at startup when `ADMIN_DATABASE_URL` is set (local convenience). In production that variable is never set, and migrations run as a separate step with `python -m scripts.migrate`.

**Full stack in Docker.** `docker compose up --build` runs everything: the database, a one-shot `setup` service that runs the migration and creates the restricted role (local dev password `localdevpass123`, or whatever `APP_ROLE_PASSWORD` is set to), and the API, which waits for `setup` and then connects as the restricted role so row-level security applies. Compose overrides `DATABASE_URL` and `ADMIN_DATABASE_URL` for these services, so the values in `.env` (which may point at Supabase or at `localhost`) are not used inside the containers. The gateway is not part of Docker Compose yet.

## Gateway (Go)

A small Go service in `gateway/` (own `go.mod`, standard library only) that sits in front of FastAPI. Run it in a second terminal while the API is running:

```bash
cd gateway
go run .                                   # listens on :8080, proxies to http://localhost:8000
# PORT=9000 BACKEND_URL=http://localhost:8000 go run .   (PowerShell: $env:PORT = "9000")
curl localhost:8080/health                 # {"status":"ok"}  answered by the gateway itself
curl -i -H "Authorization: Bearer trag_..." -H "Content-Type: application/json" \
     -d '{"question": "What is the default health check path?"}' localhost:8080/query
```

What it does today:
- **Routes:** `GET /health` is answered by the gateway; `POST /query` and `POST /ingest` are proxied to `BACKEND_URL` (reverse proxy: the client never chooses the backend). Authentication stays in FastAPI; the gateway forwards the `Authorization` header untouched.
- **Request IDs:** every request gets a fresh random ID in `X-Request-ID`, even if the client sent one, so clients cannot spoof it. The ID is forwarded to FastAPI, returned in the response header and included in every log line (`request_id`).
- **Logging:** one JSON line per request (method, path, request ID, duration), including 404 and 405, because the middleware wraps the whole router. Middleware order is `requestID(logging(mux))`.
- **Timeouts:** the proxy waits at most 60 seconds for the backend's response headers (sized for Render's roughly one-minute cold start). A timeout returns 504; any other upstream failure (for example connection refused) returns 502. Both are logged with the request ID.
- **Shutdown:** on Ctrl+C or SIGTERM the server stops accepting connections and lets in-flight requests finish (up to 10 seconds).

Planned (part 2): edge checks, a per-tenant rate limit, usage counters. The planned request order is logging, edge checks, rate limit, proxy.

Not covered yet: the gateway has no automated tests, and it has not been deployed. When deploying it in front of Render, the proxy must set the `Host` header to the backend's host.

## Tests

```bash
python -m pytest tests               # key helpers, auth dependency, leak tests
python -m pytest tests/test_leaks.py -v
```

The leak tests need a database with the schema and the restricted role in place (the local Docker one). They refuse to run against a non-local host unless `LEAK_TESTS_ALLOW_REMOTE=1` is set.

## Repo structure

```
app/
  main.py        # FastAPI routes only
  config.py      # env-based settings
  db.py          # only module that touches the DB driver; schema, RLS, tenant-scoped connections
  auth.py        # API-key dependency: Bearer key -> tenant_id (401 otherwise)
  keys.py        # key generation and hashing (pure functions)
  schemas.py     # request/response models
  embed.py       # embed(texts) -> vectors (shared by ingest and retrieve)
  ingest.py      # load, chunk, embed, store (tenant-scoped)
  retrieve.py    # tenant-scoped vector search, single entry point
  generate.py    # prompt + LLM call
gateway/
  main.go        # Go reverse proxy: /health, request IDs, logging, timeouts, graceful shutdown
  go.mod
scripts/
  create_tenant.py    # create a tenant and issue an API key (owner connection, run by hand)
  setup_app_role.py   # run the migration, create the restricted role and its grants
  migrate.py          # apply schema and RLS policies as the table owner
eval/            # questions.json, run_eval.py (--tenant), check_evidence.py, results/ (saved runs)
sql/init.sql     # pgvector extension and Phase 1 schema (the Phase 2 migration lives in db.py)
data/docs/       # eval corpus (Harbor docs)
docs/            # architecture diagram (architecture.svg)
tests/           # test_keys.py, test_auth.py, test_leaks.py, ...
docker-compose.yml  # db, one-shot setup (migration + restricted role), api
phase3.md        # design for async ingestion
```

## Decisions log

| Decision | Choice | Why |
|---|---|---|
| Backend language | Python + FastAPI | ML ecosystem is Python-first; one language for API and workers |
| Vector store | Postgres + pgvector | One fewer service; reused for tenant filtering in Phase 2 |
| Embedding model | bge-small-en-v1.5 (384-d) | Small enough for Render's ~512 MB limit |
| Chunk size / overlap | 300 / 50 words (starting point) | Tune using the eval set |
| Top-k | 5 (starting point) | Tune using the eval set |
| Generation LLM | `openai/gpt-oss-120b` on Groq, reasoning effort low | Hosted, free tier, behind a single `generate()` function so it can be swapped |
| Eval corpus | Harbor docs: 2 fictional markdown files, ~1,600 words | The model cannot answer from prior knowledge, so the eval tests retrieval. The TenantRAG README was held back for Phase 2 tenant-isolation tests |
| Isolation model | One shared table with a `tenant_id` column | Simple and cheap; per-tenant tables or databases are stronger but costly at scale |
| Isolation layers | App-level filter first, row-level security second | If one layer has a bug, the other still protects |
| API key format | 32 random bytes, `trag_` prefix, shown once, SHA-256 hash stored | Keys are random, so a fast hash is enough and keeps the per-request lookup cheap |
| Tenant creation | Local script, no public endpoint | Less attack surface |
| Missing tenant context | Fail closed (zero rows, not all rows) | A bug should leak nothing |
| Database roles | Owner for migrations, restricted role (no BYPASSRLS, not owner) for the API | RLS does not apply to owners or BYPASSRLS roles, so the app must not connect as one |
| Auth failures | One identical 401 for every failure | A caller cannot distinguish a wrong key from a revoked one |
| Migrations | A separate step run as the owner, not at app startup | The live app connects as the restricted role, which cannot alter tables, and the owner login never needs to exist in the running service |
| Production secrets | Production URLs only in Render's environment, entered into a terminal through a hidden prompt for one-off work | Keeps database passwords out of `.env`, shell history and the repo |
| Gateway language | Go, standard library only | Learning goal, and it is the stack used for backend work at CoE DSAI; `net/http` and `httputil` cover a reverse proxy |
| Gateway role | Reverse proxy; auth stays in FastAPI | One place decides who a caller is; the gateway handles cross-cutting concerns (IDs, logs, timeouts, later rate limits) |
| Request IDs | Always generated by the gateway, never trusted from the client | A client cannot forge or reuse an ID to confuse the logs |
| Middleware scope | Wrap the whole router, not individual routes | Logs 404 and 405 too; wrapping per route logged 1 of 3 test requests |
| Upstream timeout | `ResponseHeaderTimeout` of 60 s on a cloned default transport; 504 on timeout, 502 otherwise | A hung backend must not hold connections forever; 60 s covers a Render cold start; cloning keeps the default dial timeouts and connection pooling |
| Compose setup | One-shot `setup` service runs the migration and creates the restricted role; `api` waits for it and connects as that role | The Compose stack must exercise row-level security; a superuser connection would skip it silently |
| Job status (Phase 3 design) | Job records in Postgres; Redis holds only job IDs | Free Redis is in-memory; Postgres survives restarts |
| Upload storage (Phase 3 design) | File bytes in Postgres with a size cap for now; MinIO in Phase 4 | No new service yet; known limit: database bloat |
| Job write (Phase 3 design) | Document, chunks and the `succeeded` update in one transaction | A killed worker leaves nothing behind, so a retry cannot duplicate chunks |
| Dead workers (Phase 3 design) | A job `running` longer than a limit goes back to `queued`; `failed` after 3 attempts | A crashed worker never finishes its job |

## Evaluation

`eval/questions.json` holds 20 questions over the Harbor docs: 8 direct lookups, 4 paraphrased, 3 needing two nearby facts, and 5 unanswerable. Retrieval and answers are scored separately so failures can be traced to the right stage. Since Phase 2 the eval runs as a named tenant (default: `default`, which owns the Harbor docs).

```bash
python -m eval.check_evidence                       # check evidence phrases against the docs before ingesting
python -m eval.run_eval --no-judge                  # retrieval only (hit@1, hit@k, MRR), no LLM calls
python -m eval.run_eval --no-judge --tenant default # explicit tenant
python -m eval.run_eval                             # adds LLM-judged answer accuracy and refusal accuracy
```

Each run is saved to `eval/results/` together with the config that produced it, including the tenant. The judge is the same model that generates answers, so it may grade its own style generously; spot-check saved runs by hand.

## Results

Phase 1 baseline (chunk 300 / overlap 50, top-k 5, `bge-small-en-v1.5`, `openai/gpt-oss-120b`):

| Metric | Value |
|---|---|
| Phase 1 retrieval hit@1 | 0.53 |
| Phase 1 retrieval hit@5 | 0.93 |
| Phase 1 retrieval MRR | 0.70 |
| Phase 1 answer accuracy | 0.93 (judged by the generating model) |
| Phase 1 refusal accuracy | 1.00 (5 unanswerable questions) |
| Phase 2 tenant `default` retrieval (restricted role, RLS on) | 0.53 / 0.93 / 0.70, identical to the Phase 1 baseline |
| Phase 2 leak tests (app level and database level) | 14 of 14 passing, locally and against the deployed database |
| RAG vs RAG + LoRA (Phase 4) | _tbd_ |
| p95 latency at N req/s (Phase 5) | _tbd_ |

Caveats:
- The corpus is about 7 chunks, so hit@5 covers most of it and is close to saturated. hit@1 and MRR are the more informative numbers.
- With 15 answerable questions, one question moves a score by about 7 points. Only large differences between runs are meaningful.
- Known failure: q08 ("How long does a personal API token stay valid?") misses retrieval. The evidence is in chunk 0, a long mixed chunk that ranks poorly, and the generator correctly refuses. Candidate fixes to test against this baseline: smaller chunks, and the bge query prefix for queries.
- Duplicate ingestion lowers these scores: every document stored twice put copies of the same chunk in the top 5 and pushed q05 and q08 out of range (hit@5 0.87, MRR 0.64). The live database had accumulated several copies of each file through repeated ingestion, the same failure at a larger scale. Check `select source, count(*) from documents group by 1;` before trusting a run.

## Notes on fine-tuning

- Most RAG failures are retrieval failures. Fix chunking, retrieval, and prompts before fine-tuning.
- LoRA is for style, format, and domain behavior, not for teaching new facts.
- The eval baseline from Phase 1 is what makes any later improvement measurable, including an honest negative result.

## Deployment notes (Render + Supabase)

- Build and test locally first; deploy at the end of each phase.
- Free instances sleep and have about 512 MB of memory, so use a small embedding model.
- Disk is ephemeral, so keep vectors in managed Postgres.
- Free databases are limited and may expire; do not treat the deployed copy as permanent storage.
- The service runs from the Dockerfile and connects to a managed Supabase Postgres (pgvector) instance through its connection pooler. Config comes from Render environment variables (`DATABASE_URL`, `GROQ_API_KEY`); the app listens on Render's `PORT`.
- The gateway is not deployed. Render's free web services spin down after 15 minutes idle, so a gateway in front of a sleeping API needs the 60 second upstream timeout above.
- Keep production database URLs only in Render's environment variables, never in a local `.env`. Running Phase 2 migrations against the shared database breaks a deployed Phase 1 `/ingest`, because the old code does not send a `tenant_id`.

**Phase 2 deployment procedure**
1. As the table owner (URL entered through a hidden prompt into `ADMIN_DATABASE_URL` for that terminal only), run `python -m scripts.setup_app_role`. It migrates the schema (existing rows move to the `default` tenant) and creates the restricted role.
2. Revoke the database privileges that Supabase's public API roles (`anon`, `authenticated`) get on the four tables, and check the row counts did not change.
3. Create production keys with `python -m scripts.create_tenant`.
4. Deploy the new code while Render still uses the owner login (the code works with it) and check the live URL.
5. Point Render's `DATABASE_URL` at the restricted role through the pooler (the pooler username includes the project reference). Never set `ADMIN_DATABASE_URL` on Render.
6. Run the leak tests against the deployed database with `LEAK_TESTS_ALLOW_REMOTE=1`, then close the terminal so the secrets leave its environment. 

If a step goes wrong, point Render back at the previous login and redeploy the previous commit; the Phase 1 schema can be restored by disabling RLS, dropping both `tenant_id` columns and the `api_keys` and `tenants` tables (the documents and chunks stay).