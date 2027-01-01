# TenantRAG

A multi-tenant RAG backend with row-level-security isolation, asynchronous document ingestion, and a Go gateway. Each tenant uploads documents and asks questions over them; one shared deployment serves many tenants without leaking data between them. Built as a personal project to learn system design: multi-tenancy, queues and workers, an edge gateway, and measuring retrieval quality.

**Live demo:** [https://tenantrag.onrender.com/docs](https://tenantrag.onrender.com/docs) (Swagger UI; free instance, so the first request after idle takes about a minute). `/ingest` and `/query` need an API key, issued by the project owner. The live demo currently runs the Phase 2 code; asynchronous ingestion and the gateway run locally until they are deployed.

## Why this project

- **Backend:** APIs, auth, queues, workers, databases
- **System design:** isolation, failure handling, bottlenecks, cost tradeoffs
- **ML:** embeddings, retrieval, evaluation

The goal is a set of claims backed by numbers, not a buzzword stack: isolation proven by tests, ingestion that survives a killed worker, retrieval quality measured on a fixed eval set, and a load-test result (see [Results](#results)).

## Architecture

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/architecture.svg">
  <img alt="TenantRAG architecture" src="docs/architecture.svg">
</picture>

API-key auth lives inside the FastAPI app (a dependency that resolves the key to a `tenant_id`). A small Go gateway sits in front of FastAPI and handles request IDs, request logging and upstream timeouts; edge checks and rate limiting are added to it next (see [Gateway](#gateway-go)).

**Flows**
- **Query:** the gateway tags the request with an ID and proxies it -> the API resolves the API key to `tenant_id` -> retrieval returns that tenant's top chunks -> the LLM answers from them.
- **Ingest:** the gateway proxies the upload -> the API validates it, stores the file and a `queued` job row, pushes the job ID to Redis, and returns `202` with a `job_id` -> a worker claims the job, chunks and embeds the file, and writes the document, its chunks and the `succeeded` status in one transaction -> the client polls `GET /jobs/{id}`.

**What exists now:** Client -> Go gateway (request ID, logging, timeout) -> FastAPI (API-key auth) -> tenant-scoped pgvector (row-level security) -> LLM, plus a Redis-backed worker for ingestion.

## Key design decisions

1. **Tenant isolation in two layers:** a `tenant_id` filter in a single data-access layer, plus Postgres row-level security underneath, with cross-tenant leak tests. Details in [Multi-tenancy](#multi-tenancy).
2. **FastAPI is the single source of truth for auth.** Hashed keys, RLS and the leak tests live there; the gateway never passes a trusted `tenant_id` header.
3. **Postgres is the source of truth for job state.** Redis only carries job IDs, so a Redis restart cannot lose a job record.
4. **Ingestion is asynchronous and all-or-nothing.** A job is a state machine (`queued`, `running`, `succeeded` or `failed`), and a job's document, chunks and final status are written in one transaction.
5. **Go owns the thin edge, Python owns everything that touches models.** The gateway handles IDs, logs, timeouts and (next) rate limits; ingestion, retrieval and generation stay together in Python.

## Phases

| Phase | Scope | Status |
|---|---|---|
| 1 | Single-tenant RAG: `/ingest`, `/query`, eval set, Docker, Render deploy | Complete |
| 2 | Multi-tenancy: API-key auth, tenant-scoped data, row-level security, isolation tests | Complete (deployed) |
| 3 | Async ingestion: `jobs` table, Redis queue, worker, `GET /jobs/{id}` | Core done and tested locally; reliability work in progress (see [phase3.md](phase3.md)) |
| Gateway (Go) | Part 1: `/health`, reverse proxy, request IDs, logging, timeouts. Part 2: edge checks, shared secret, rate limiting, tests, Docker | Part 1 done (local); part 2 planned |
| 4 | Retrieval quality: larger eval corpus, hybrid search, source citations, CI eval gate | Planned |
| 5 | Proof and packaging: deletion test, isolation write-up, load test, demo video | Planned |

Target finish: 29 January 2027.

### Phase 1 checklist
- [x] Skeleton: FastAPI app, `/health`
- [x] Ingest: load, chunk, embed, store
- [x] Query: embed question, top-k retrieval, LLM answer, `/query`
- [x] Eval: 20 Q/A pairs (15 answerable, 5 unanswerable), `run_eval.py`, baseline recorded (see [Results](#results))
- [x] Containerize: Dockerfile and Docker Compose with pgvector, config via env only
- [x] Deploy to Render (Docker web service, Supabase Postgres)

### Phase 2 checklist
- [x] Data model: `tenants`, `api_keys` (hash only), `tenant_id` on `documents` and `chunks`; idempotent migration that moves existing rows to a `default` tenant
- [x] Tenant and key creation through a local script (no public endpoint)
- [x] API-key authentication on `/ingest` and `/query` (401 for missing, malformed, unknown or revoked keys; `/health` stays public)
- [x] Tenant-scoped data layer: every read and write goes through `db.py`, `retrieve.py` and `ingest.py` with a required `tenant_id`
- [x] Row-level security on `documents` and `chunks`, with the API connecting as a restricted role
- [x] Leak tests at the app level and the database level
- [x] Per-tenant eval: `default` tenant matches the Phase 1 baseline
- [x] Deploy: migrations out of app startup, restricted role on Supabase, leak tests passing against the deployed database

### Phase 3 checklist
- [x] Full-stack `docker compose up --build` works with the restricted role (one-shot `setup` service) and Redis
- [x] Design: job states, `jobs` table, file storage, failure handling ([phase3.md](phase3.md))
- [x] `jobs` table with row-level security and grants for the restricted role
- [x] Job helpers in `db.py`: `create_job`, `get_job`, atomic `claim_job`, `finish_job`, `fail_job`
- [x] Ingest split into `prepare_chunks` (no database) and `store_document` (one transaction)
- [x] Redis queue (`app/jobqueue.py`) and worker (`app/worker.py`) with graceful shutdown
- [x] `POST /ingest` returns 202 and a job ID; `GET /jobs/{id}` returns the status
- [x] Tests: a tenant cannot see another tenant's jobs (API and database level); 39 tests pass
- [ ] `worker` service in Docker Compose
- [ ] Lease and retry sweep: a job `running` too long goes back to `queued`, `failed` after 3 attempts, `queued` jobs whose Redis message was lost are re-queued
- [ ] Retry policy: bad input fails at once, transient errors retry
- [ ] Test: a killed worker leaves no partial chunks
- [ ] Decide where the worker runs on free Render, and deploy the `jobs` grants to Supabase

### Gateway checklist
- [x] Milestone 1: `GET /health`, port from `PORT`, JSON request logging, graceful shutdown
- [x] Milestone 2: reverse proxy for `POST /query` and `POST /ingest` to `BACKEND_URL`, a request ID on every request (forwarded, returned and logged), upstream response timeout (504 on timeout, 502 on other upstream errors)
- [ ] Part 2: edge checks on the `Authorization` header, a shared-secret header so FastAPI accepts only gateway traffic (`/docs` and `/health` exempt), in-memory rate limiting with 429 and `Retry-After`, a `GET /jobs/{id}` route, table-driven tests, Dockerfile and Compose entry

### Phase 4 checklist (retrieval quality)
- [ ] Larger eval corpus (a few dozen messy documents) and more questions, so hit@1 and MRR mean something
- [ ] Hybrid search (Postgres full-text plus vectors), with one before/after table
- [ ] Source citations with each answer, hand-checked on a sample of answers
- [ ] CI gate: tests and the retrieval-only eval on every push, failing if a metric drops below a threshold

### Phase 5 checklist (proof and packaging)
- [ ] Deletion test: deleting a document or tenant removes its chunks, vectors and job records, and nothing is retrievable afterwards
- [ ] Isolation write-up (one page), and a test that fails if the app ever connects as a privileged role
- [ ] Load test: p95 latency, where the time goes, and the bottleneck
- [ ] Demo video, final README and diagrams

## Stack

| Concern | Choice |
|---|---|
| Gateway | Go standard library: `net/http`, `httputil.ReverseProxy`, `log/slog` |
| API | FastAPI (Python) |
| Vector store + metadata | Postgres + pgvector |
| Queue | Redis (job IDs only) |
| Auth | API keys (SHA-256 hash stored), FastAPI dependency |
| Isolation | `tenant_id` filter + Postgres row-level security |
| Embeddings | Small model via ONNX (default `bge-small-en-v1.5`, 384-d) |
| LLM | Hosted API (Groq) behind a single `generate()` function |
| Packaging | Docker + Docker Compose |
| Planned | Postgres full-text search for hybrid retrieval, GitHub Actions for the eval gate, Locust or k6 for load testing |

## Multi-tenancy

**Isolation model.** One shared schema; `documents`, `chunks` and `jobs` each carry a NOT NULL, indexed `tenant_id`. Chunks carry it directly so a similarity search filters and applies RLS on one table with no join. Per-tenant tables or databases isolate more strongly but cost far more at scale.

**Two layers.** (1) The data layer (`db.py`, `retrieve.py`, `ingest.py`) always filters or tags by `tenant_id`; routes never build SQL. (2) Postgres row-level security enforces the same rule inside the database, so a forgotten filter in Python still cannot leak rows.

**API keys.** `trag_` + 32 random bytes (`secrets.token_urlsafe`), shown once. Only the SHA-256 hash and an 8-character prefix are stored. A fast hash is appropriate because keys are high-entropy; slow password hashes defend low-entropy passwords. A key is revoked once `revoked_at` is set, and revoked keys never match. Missing, malformed, unknown and revoked keys all return the same 401, so a caller cannot tell them apart. Tenants are created by a local script, not an endpoint, so there is no public way to create one.

**RLS setup.** Policies on `documents`, `chunks` and `jobs` compare `tenant_id` with the per-transaction setting `app.tenant_id` (`set_config(..., true)`, so the value cannot leak across pooled connections). No setting means zero rows (fail closed), and `WITH CHECK` blocks writing a row tagged for another tenant. The API and the worker connect as `tenantrag_app`: not a superuser, no BYPASSRLS, not the table owner, with only the grants they need (select and insert on `documents` and `chunks`, select, insert and update on `jobs`, and read access to three columns of `api_keys` for the key lookup). Migrations run as the table owner through `ADMIN_DATABASE_URL`. RLS is silently skipped for table owners, superusers and BYPASSRLS roles (Supabase's default `postgres` role is one of these, and so is the superuser of the Compose database image), so the restricted role is what makes the policies real.

**Leak tests** (`tests/test_leaks.py`, throwaway tenants that are deleted afterwards).
- *App level:* retrieval and `/query` return only the caller's chunks in both directions; the same question gives each tenant its own sources; searching for the other tenant's secret finds nothing; a document ingested through `/ingest` is invisible to the other tenant; another tenant's `GET /jobs/{id}` returns 404; a missing or bad key gets 401 on the job route; retrieval without a tenant is refused.
- *Database level, as the restricted role:* the role is not superuser, BYPASSRLS or owner; no tenant set returns zero rows (including `jobs`); a tenant context sees only its own rows and jobs; inserting a document, chunk or job for another tenant is rejected; writes without a tenant are rejected; the tenant setting does not carry into the next transaction; the role cannot read `tenants` or key metadata.
- They run against the local database by default and refuse any other host. For the post-deploy check, `LEAK_TESTS_ALLOW_REMOTE=1` opts in explicitly. The Phase 2 set (14 tests) passed both locally and against the deployed database; the Phase 3 additions bring the file to 17 tests.

**Known limits.**
- HNSW applies the tenant filter after the index search, so `hnsw.ef_search` is raised to 100 per query. Many tenants may need iterative scans (pgvector 0.8+) or partitioning.
- Foreign-key checks bypass RLS, so a chunk could reference another tenant's `document_id`. No write path accepts a document id from the caller, and a composite foreign key would close this.

## Asynchronous ingestion

`POST /ingest` no longer does the work. It checks the file type (`.txt`, `.md`, `.pdf`; 400 otherwise), rejects empty files (400) and files over 10 MB (413), stores the bytes and a job row in Postgres, pushes `{tenant_id, job_id}` to a Redis list, and returns `202` with the job ID. If Redis is down the API returns 503; the job row is already saved.

**Job states:** `queued` -> `running` -> `succeeded` or `failed`. `GET /jobs/{id}` returns the status, filename, error (if any), chunk count and document ID. A job that belongs to another tenant looks exactly like a job that does not exist (404).

**How the worker stays correct**
- **Atomic claim:** `UPDATE ... WHERE id = %s AND status = 'queued' RETURNING ...`, so two workers can never take the same job.
- **All-or-nothing write:** the document, its chunks and the `succeeded` update happen in one transaction on the tenant's connection. A worker killed midway leaves no partial chunks, so a retry cannot duplicate them. Loading and embedding happen before the transaction opens, so no database connection is held during slow work.
- **RLS applies in the worker:** the tenant ID comes from the queue message and the worker uses the same tenant-scoped connection as the API, as the restricted role.
- **Failures are recorded:** any exception marks the job `failed` with a short error message, clears the stored file bytes, and the worker keeps running. SIGINT and SIGTERM stop it after the current job.

**Known limits (and what is planned)**
- A message popped from Redis by a worker that crashes before it claims the job is lost from Redis; the job stays `queued` in Postgres. A re-queue sweep will fix this.
- A job stuck in `running` after a worker dies is not recovered yet. Planned: a lease (about 10 minutes), then back to `queued`, and `failed` after 3 attempts.
- Uploaded bytes live in Postgres (`BYTEA`, 10 MB cap) to avoid a new service; the cost is database size. An object store would replace this if uploads grow.

## Run locally

The stack needs two database logins (owner for migrations, restricted role for the API and worker) and Redis. The commands below are for a bash-style shell; on Windows PowerShell use `curl.exe`.

```bash
cp .env.example .env                 # add your GROQ_API_KEY and the database URLs below
docker compose up -d db redis       # Postgres + pgvector (host port 5433) and Redis (host port 6379)
python -m scripts.setup_app_role     # runs the migration and creates the restricted role (prompts for its password, or reads APP_ROLE_PASSWORD)
python -m scripts.create_tenant "Acme Corp"      # prints an API key once; only its hash is stored
uvicorn app.main:app --reload        # terminal 1: the API
python -m app.worker                 # terminal 2: the worker
```

Environment (`.env`, never committed):

```
DATABASE_URL=postgresql://tenantrag_app:<app password>@localhost:5433/tenantrag
ADMIN_DATABASE_URL=postgresql://tenantrag:tenantrag@localhost:5433/tenantrag
REDIS_URL=redis://localhost:6379/0
GROQ_API_KEY=...
```

Use the API from the Swagger UI at `http://localhost:8000/docs` (click **Authorize** and paste the key), or with curl:

```bash
# upload: returns 202 and a job id
curl -i -H "Authorization: Bearer trag_..." -F "file=@data/docs/harbor_cli_guide.md" localhost:8000/ingest
# {"job_id":1,"status":"queued"}

# poll the job until it is succeeded or failed
curl -H "Authorization: Bearer trag_..." localhost:8000/jobs/1

# ask a question once the job has succeeded
curl -H "Authorization: Bearer trag_..." -H "Content-Type: application/json" \
     -d '{"question": "What is the default health check path?"}' localhost:8000/query

curl localhost:8000/health           # {"status":"ok"}  (public, no key)
```

Ingest one file at a time; ingesting the same file twice duplicates its chunks and skews retrieval scores. To add another key to a tenant use `python -m scripts.create_tenant "Acme Corp" --existing`. To revoke one, set `revoked_at` on its row in `api_keys` (the 8-character prefix identifies it).

The app only runs migrations at startup when `ADMIN_DATABASE_URL` is set (local convenience). In production that variable is never set, and migrations run as a separate step with `python -m scripts.migrate`.

**Full stack in Docker.** `docker compose up --build` starts the database, Redis, a one-shot `setup` service that runs the migration and creates the restricted role (local dev password `localdevpass123`, or whatever `APP_ROLE_PASSWORD` is set to), and the API, which waits for both and connects as the restricted role so row-level security applies. Compose overrides `DATABASE_URL`, `ADMIN_DATABASE_URL` and `REDIS_URL` for these services, so the values in `.env` are not used inside the containers. A `worker` service and the gateway are not part of Compose yet; run the worker as above. The Compose `api` and a local `uvicorn` both use port 8000, so run `docker compose stop api` when developing with `uvicorn`.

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
- **Routes:** `GET /health` is answered by the gateway; `POST /query` and `POST /ingest` are proxied to `BACKEND_URL` (reverse proxy: the client never chooses the backend). Authentication stays in FastAPI; the gateway forwards the `Authorization` header untouched. `GET /jobs/{id}` is not proxied yet, so until it is added, poll jobs on the API directly.
- **Request IDs:** every request gets a fresh random ID in `X-Request-ID`, even if the client sent one, so clients cannot spoof it. The ID is forwarded to FastAPI, returned in the response header and included in every log line (`request_id`).
- **Logging:** one JSON line per request (method, path, request ID, duration), including 404 and 405, because the middleware wraps the whole router. Middleware order is `requestID(logging(mux))`.
- **Timeouts:** the proxy waits at most 60 seconds for the backend's response headers (sized for Render's roughly one-minute cold start). A timeout returns 504; any other upstream failure (for example connection refused) returns 502. Both are logged with the request ID.
- **Shutdown:** on Ctrl+C or SIGTERM the server stops accepting connections and lets in-flight requests finish (up to 10 seconds).

Planned (part 2), in this request order: logging, edge checks, rate limit, proxy. The rate limiter is in-memory, keyed by a hash of the API key with eviction of idle buckets, and answers 429 with `Retry-After`. A shared-secret header will let FastAPI accept only gateway traffic, with `/docs` and `/health` exempt so the demo link keeps working.

Not covered yet: the gateway has no automated tests, and it has not been deployed. When deploying it in front of Render, the proxy must set the `Host` header to the backend's host.

## Tests

```bash
python -m pytest tests               # key helpers, auth dependency, prompt, chunking, leak tests
python -m pytest tests/test_leaks.py -v
```

39 tests pass. The leak tests need a database with the schema and the restricted role in place (the local Docker one) and Redis running. **Stop the worker while the tests run:** the ingest test processes its own job, and a live worker could claim it first. The tests refuse to run against a non-local host unless `LEAK_TESTS_ALLOW_REMOTE=1` is set.

## Repo structure

```
app/
  main.py        # FastAPI routes only: /health, /ingest (202), /jobs/{id}, /query
  config.py      # env-based settings
  db.py          # only module that touches the DB driver; schema, RLS, tenant-scoped connections, job helpers
  auth.py        # API-key dependency: Bearer key -> tenant_id (401 otherwise)
  keys.py        # key generation and hashing (pure functions)
  schemas.py     # request/response models
  embed.py       # embed(texts) -> vectors (shared by ingest and retrieve)
  ingest.py      # load, chunk, embed (prepare_chunks), store (store_document)
  retrieve.py    # tenant-scoped vector search, single entry point
  generate.py    # prompt + LLM call
  jobqueue.py    # Redis enqueue and dequeue of job IDs
  worker.py      # claims jobs, ingests, records success or failure
gateway/
  main.go        # Go reverse proxy: /health, request IDs, logging, timeouts, graceful shutdown
  go.mod
scripts/
  create_tenant.py    # create a tenant and issue an API key (owner connection, run by hand)
  setup_app_role.py   # run the migration, create the restricted role and its grants
  migrate.py          # apply schema and RLS policies as the table owner
eval/            # questions.json, run_eval.py (--tenant), check_evidence.py, results/ (saved runs)
sql/init.sql     # pgvector extension and Phase 1 schema (later schema changes live in db.py)
data/docs/       # eval corpus (Harbor docs)
docs/            # architecture diagram
tests/           # test_keys.py, test_auth.py, test_chunking.py, test_prompt.py, test_leaks.py
docker-compose.yml  # db, redis, one-shot setup (migration + restricted role), api
phase3.md        # design for async ingestion
```

## Decisions log

| Decision | Choice | Why |
|---|---|---|
| Backend language | Python + FastAPI | ML ecosystem is Python-first; one language for API and workers |
| Vector store | Postgres + pgvector | One fewer service; reused for tenant filtering |
| Embedding model | bge-small-en-v1.5 (384-d) | Small enough for Render's ~512 MB limit |
| Chunk size / overlap | 300 / 50 words (starting point) | Tune using the eval set |
| Top-k | 5 (starting point) | Tune using the eval set |
| Generation LLM | `openai/gpt-oss-120b` on Groq, reasoning effort low | Hosted, free tier, behind a single `generate()` function so it can be swapped |
| Eval corpus | Harbor docs: 2 fictional markdown files, ~1,600 words | The model cannot answer from prior knowledge, so the eval tests retrieval. It is small and will be grown in Phase 4 |
| Isolation model | One shared table with a `tenant_id` column | Simple and cheap; per-tenant tables or databases are stronger but costly at scale |
| Isolation layers | App-level filter first, row-level security second | If one layer has a bug, the other still protects |
| API key format | 32 random bytes, `trag_` prefix, shown once, SHA-256 hash stored | Keys are random, so a fast hash is enough and keeps the per-request lookup cheap |
| Tenant creation | Local script, no public endpoint | Less attack surface |
| Missing tenant context | Fail closed (zero rows, not all rows) | A bug should leak nothing |
| Database roles | Owner for migrations, restricted role (no BYPASSRLS, not owner) for the API and worker | RLS does not apply to owners or BYPASSRLS roles, so the app must not connect as one |
| Auth failures | One identical 401 for every failure | A caller cannot distinguish a wrong key from a revoked one |
| Auth ownership | FastAPI only; the gateway forwards the header and never sends a trusted `tenant_id` | One place decides who a caller is |
| Migrations | A separate step run as the owner, not at app startup | The live app connects as the restricted role, which cannot alter tables |
| Production secrets | Production URLs only in Render's environment, entered into a terminal through a hidden prompt for one-off work | Keeps database passwords out of `.env`, shell history and the repo |
| Language split | Go for the thin edge, Python for everything that touches models | Learning goal plus a real boundary; no rewriting of working Python in Go |
| Gateway | Go standard library only; reverse proxy | `net/http` and `httputil` cover it; it handles cross-cutting concerns (IDs, logs, timeouts, later rate limits) |
| Request IDs | Always generated by the gateway, never trusted from the client | A client cannot forge or reuse an ID to confuse the logs |
| Middleware scope | Wrap the whole router, not individual routes | Logs 404 and 405 too; wrapping per route logged 1 of 3 test requests |
| Upstream timeout | `ResponseHeaderTimeout` of 60 s on a cloned default transport; 504 on timeout, 502 otherwise | A hung backend must not hold connections forever; 60 s covers a Render cold start; cloning keeps the default dial timeouts and connection pooling |
| Rate-limit key (planned) | A hash of the API key, idle buckets evicted | Limits per caller without storing keys; invalid keys get their own buckets, so eviction matters |
| Compose setup | One-shot `setup` service runs the migration and creates the restricted role; `api` waits for it and connects as that role | The Compose stack must exercise row-level security; a superuser connection would skip it silently |
| Job status | Job records in Postgres; Redis holds only job IDs | Free Redis is in-memory with no persistence; Postgres survives restarts |
| Job claim | Atomic `UPDATE ... WHERE status = 'queued' RETURNING` | Two workers cannot take the same job |
| Upload storage | File bytes in Postgres (`BYTEA`, 10 MB cap), cleared when the job finishes | No new service; known limit is database bloat |
| Job write | Document, chunks and the `succeeded` update in one transaction | A killed worker leaves nothing behind, so a retry cannot duplicate chunks |
| Slow work | Load and embed before opening the write transaction | No database connection is held while embedding |
| Dead workers (planned) | A job `running` longer than a limit goes back to `queued`; `failed` after 3 attempts | A crashed worker never finishes its job |
| Scope | Per-tenant fine-tuning and model serving dropped from this project | The remaining scope (isolation, reliable ingestion, gateway, measured retrieval, load test) carries the project's claims |

## Evaluation

`eval/questions.json` holds 20 questions over the Harbor docs: 8 direct lookups, 4 paraphrased, 3 needing two nearby facts, and 5 unanswerable. Retrieval and answers are scored separately so failures can be traced to the right stage. The eval runs as a named tenant (default: `default`, which owns the Harbor docs).

```bash
python -m eval.check_evidence                       # check evidence phrases against the docs before ingesting
python -m eval.run_eval --no-judge                  # retrieval only (hit@1, hit@k, MRR), no LLM calls
python -m eval.run_eval --no-judge --tenant default # explicit tenant
python -m eval.run_eval                             # adds LLM-judged answer accuracy and refusal accuracy
```

Each run is saved to `eval/results/` together with the config that produced it, including the tenant. The judge is the same model that generates answers, so it may grade its own style generously; spot-check saved runs by hand. Phase 4 adds a CI job that runs the retrieval-only eval (no LLM calls) on every push.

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
| Leak tests (app level and database level) | 14 of 14 at Phase 2, locally and against the deployed database; 17 of 17 locally after Phase 3 |
| Full test suite | 39 of 39 passing locally |
| Hybrid search vs vector-only, hit@1 and MRR (Phase 4) | _tbd_ |
| Cited-answer accuracy on a hand-checked sample (Phase 4) | _tbd_ |
| p95 latency at N req/s, and where the time goes (Phase 5) | _tbd_ |

Caveats:
- The corpus is about 7 chunks, so hit@5 covers most of it and is close to saturated. hit@1 and MRR are the more informative numbers, and Phase 4 grows the corpus so they mean more.
- With 15 answerable questions, one question moves a score by about 7 points. Only large differences between runs are meaningful.
- Known failure: q08 ("How long does a personal API token stay valid?") misses retrieval. The evidence is in chunk 0, a long mixed chunk that ranks poorly, and the generator correctly refuses. Candidate fixes to test against this baseline: hybrid search, smaller chunks, and the bge query prefix for queries.
- Duplicate ingestion lowers these scores: every document stored twice put copies of the same chunk in the top 5 and pushed q05 and q08 out of range (hit@5 0.87, MRR 0.64). Check `select source, count(*) from documents group by 1;` before trusting a run, and use a throwaway tenant for ingestion tests so the `default` tenant's eval data stays clean.

## Future work

Out of scope for this project, deliberately: per-tenant model adapters and fine-tuning, streaming responses, provider fallback in the gateway, distributed tracing, per-tenant usage counters and a `/usage` endpoint, a Redis token-bucket rate limiter, a reranker, guardrails, and an object store for uploads. The design leaves room for them (the generation step sits behind one function, the queue carries only IDs, the gateway is a separate service), but none is built or claimed.

## Deployment notes (Render + Supabase)

- Build and test locally first; deploy at the end of each phase.
- Free instances sleep after 15 minutes idle and take about a minute to wake, and have about 512 MB of memory, so use a small embedding model. With a gateway and an API both on free instances, the first request after idle can wait through two cold starts, hence the generous proxy timeout.
- Free web services cannot receive private network traffic, so the gateway would call FastAPI over its public URL, which is why a shared-secret header is planned.
- There are no free background workers. In a deployed demo the worker would run inside the FastAPI process; the separate-worker version runs in local Docker Compose. This decision is not made yet.
- Free Redis (Key Value) is small (25 MB, 50 connections) and has no persistence, so a restart clears it. That is why Postgres holds the job state, why Redis carries only IDs, and why the re-queue sweep on startup is needed.
- Disk is ephemeral, so keep vectors in managed Postgres. The service runs from the Dockerfile and connects to a managed Supabase Postgres (pgvector) instance through its connection pooler. Config comes from Render environment variables (`DATABASE_URL`, `GROQ_API_KEY`); the app listens on Render's `PORT`.
- Keep production database URLs only in Render's environment variables, never in a local `.env`. Running migrations against the shared database breaks the deployed code if it is older than the schema.
- The live demo runs the Phase 2 code. Deploying Phase 3 means running `setup_app_role` against Supabase first, so the restricted role gets its `jobs` grants and the `jobs` table exists.

**Phase 2 deployment procedure**
1. As the table owner (URL entered through a hidden prompt into `ADMIN_DATABASE_URL` for that terminal only), run `python -m scripts.setup_app_role`. It migrates the schema (existing rows move to the `default` tenant) and creates the restricted role.
2. Revoke the database privileges that Supabase's public API roles (`anon`, `authenticated`) get on the tenant tables, and check the row counts did not change.
3. Create production keys with `python -m scripts.create_tenant`.
4. Deploy the new code while Render still uses the owner login (the code works with it) and check the live URL.
5. Point Render's `DATABASE_URL` at the restricted role through the pooler (the pooler username includes the project reference). Never set `ADMIN_DATABASE_URL` on Render.
6. Run the leak tests against the deployed database with `LEAK_TESTS_ALLOW_REMOTE=1`, then close the terminal so the secrets leave its environment.

If a step goes wrong, point Render back at the previous login and redeploy the previous commit; the Phase 1 schema can be restored by disabling RLS, dropping both `tenant_id` columns and the `api_keys` and `tenants` tables (the documents and chunks stay).