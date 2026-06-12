# Architecture & Design — AI-Powered Transaction Processing Pipeline

This document is the walkthrough companion to the code. It covers three things:

1. **The Blueprint** — a high-level visual diagram of the system.
2. **The "Why"** — the technical reasoning behind the structure, schema, and library choices.
3. **The Request Lifecycle** — the exact path one request takes from the API to data persistence and back.

> All diagrams below are [Mermaid](https://mermaid.js.org/) and render natively on GitHub — no external tool needed.

---

## 1. The Blueprint

### 1.1 System (container) view

Four services start together with a single `docker compose up`. A fifth dependency — **Ollama** — runs on the host and is reached over the Docker bridge.

```mermaid
flowchart LR
    Client([Client / curl / Swagger UI])

    subgraph Docker["Docker Compose network (almeno_default)"]
        API["API container<br/>FastAPI + Uvicorn<br/>(app.main)"]
        Worker["Worker container<br/>RQ SimpleWorker<br/>(worker.py)"]
        Redis[("Redis<br/>queue / broker")]
        PG[("PostgreSQL<br/>durable store")]
    end

    Host["Ollama (host)<br/>gemma3:4b<br/>host.docker.internal:11434"]
    Vol[["Shared volume<br/>/data/uploads"]]

    Client -- "HTTP :8000" --> API
    API -- "enqueue job" --> Redis
    API -- "write CSV bytes" --> Vol
    API -- "read/write Job rows" --> PG
    Redis -- "dequeue job" --> Worker
    Vol -- "read CSV bytes" --> Worker
    Worker -- "HTTP classify + narrate" --> Host
    Worker -- "write Transaction + Summary" --> PG
    Client -- "poll status / results" --> API
    API -- "read results" --> PG
```

**Key idea:** the API and the worker are the **same image** run with two different commands. They never call each other directly — they coordinate **only** through Redis (work hand-off) and PostgreSQL (shared state). This is what makes the upload endpoint able to return instantly while heavy processing happens elsewhere.

### 1.2 Code / module view

```mermaid
flowchart TB
    subgraph api["API side"]
        main["app/main.py<br/>4 endpoints"]
        schemas["app/schemas.py<br/>response models"]
        queue["app/queue.py<br/>RQ queue + Redis"]
    end

    subgraph foundation["Foundation (shared)"]
        config["app/config.py<br/>env settings"]
        database["app/database.py<br/>engine + session"]
        models["app/models.py<br/>Job / Transaction / JobSummary"]
    end

    subgraph worker["Worker side"]
        wk["worker.py<br/>RQ worker loop"]
        tasks["app/pipeline/tasks.py<br/>process_job() orchestrator"]
        cleaning["app/pipeline/cleaning.py<br/>step (a)"]
        anomaly["app/pipeline/anomaly.py<br/>step (b)"]
        llm["app/pipeline/llm.py<br/>steps (c)+(d)"]
    end

    main --> schemas
    main --> queue
    main --> models
    wk --> tasks
    tasks --> cleaning
    tasks --> anomaly
    tasks --> llm
    main --> config
    tasks --> config
    database --> config
    models --> database
    tasks --> models
```

### 1.3 The processing pipeline (inside the worker)

```mermaid
flowchart LR
    A["Raw CSV rows"] --> B["(a) Clean<br/>ISO dates · strip $<br/>uppercase · dedup"]
    B --> C["(b) Detect anomalies<br/>3x median · USD-on-domestic"]
    C --> D["(c) LLM classify<br/>blank categories<br/>BATCHED + retry"]
    D --> E["(d) LLM narrative<br/>single call<br/>narrative + risk_level"]
    E --> F["Persist<br/>Transaction rows<br/>+ JobSummary"]
```

---

## 2. The "Why" — Technical Reasoning

### 2.1 Why this folder structure

```
app/
  config.py          # settings (one source of truth)
  database.py        # engine/session lifecycle
  models.py          # ORM tables
  schemas.py         # API contract (Pydantic)
  queue.py           # queue wiring
  main.py            # HTTP layer (thin)
  pipeline/          # business logic (isolated, framework-free)
    cleaning.py
    anomaly.py
    llm.py
    tasks.py         # orchestrator
worker.py            # process entrypoint (top-level, not under app/)
tests/               # unit tests target pipeline/ pure functions
```

**Reasoning — separation by responsibility, not by type:**

- **The HTTP layer (`main.py`) is thin.** It validates input, creates a record, enqueues, and serialises responses. It contains *no* business logic. This keeps endpoints readable and means the pipeline can be tested without spinning up a web server.
- **`pipeline/` is the heart and is framework-agnostic.** `cleaning.py` and `anomaly.py` are **pure functions** — they take data in and return data out, with no DB, no network, no FastAPI. That is a deliberate choice: pure functions are trivially unit-testable (see `tests/`), and the 12 tests run in 0.1s with no Postgres/Redis/Ollama needed.
- **`tasks.py` is the only place that "knows" about both the pipeline and the database.** It orchestrates the steps and handles persistence + status transitions. Everything dirty (I/O, side effects, error handling) is concentrated here, so the step modules stay clean.
- **`config.py` is the single source of truth** for every tunable. Nothing reads `os.environ` directly; everything imports the one cached `Settings` object. Changing a batch size or DB URL is a one-line, one-place change.
- **`worker.py` lives at the top level, not inside `app/`**, because it is a *process entrypoint*, not an importable part of the application package — mirroring how `uvicorn app.main:app` is the API's entrypoint.

### 2.2 Why this database schema

Three tables, matching the assignment's suggested model:

```mermaid
erDiagram
    JOB ||--o{ TRANSACTION : "has many"
    JOB ||--|| JOB_SUMMARY : "has one"

    JOB {
        int id PK
        string filename
        enum status "pending|processing|completed|failed"
        int row_count_raw
        int row_count_clean
        datetime created_at
        datetime completed_at
        text error_message
    }
    TRANSACTION {
        int id PK
        int job_id FK
        string txn_id "nullable - some rows blank"
        string date "ISO 8601"
        string merchant
        float amount
        string currency
        string status
        string category
        string account_id
        text notes
        bool is_anomaly
        text anomaly_reason
        string llm_category
        text llm_raw_response
        bool llm_failed
    }
    JOB_SUMMARY {
        int id PK
        int job_id FK
        float total_spend_inr
        float total_spend_usd
        json top_merchants
        int anomaly_count
        text narrative
        string risk_level
    }
```

**Reasoning behind specific decisions:**

- **`Job` is the unit of work and the polling anchor.** `status` is an enum (not a free string) so invalid states are impossible at the DB level, and it is **indexed** because `GET /jobs?status=` filters on it. `row_count_raw` vs `row_count_clean` are stored separately to make the cleaning effect visible (95 → 85 proves dedup worked) and to satisfy the spec's listing requirement.
- **`Transaction` keeps the LLM's answer in a *separate* column (`llm_category`) from the original `category`.** This is intentional: we never overwrite source data with a model guess silently. The original stays auditable, `llm_category` records what the model added, and `llm_failed` flags rows the LLM couldn't reach. `txn_id` is **nullable** because the raw data legitimately has blank IDs — the schema models reality rather than rejecting it.
- **`is_anomaly` + `anomaly_reason` are stored, not computed on read.** The reason is human-readable (`"Amount 193647.29 exceeds 3x account median (9837.85)"`) so the API can explain *why* without re-running detection.
- **`JobSummary` is a 1:1 child of `Job`, not columns on `Job`.** Summary fields only exist once a job completes; keeping them in a separate table keeps `Job` lean and models the "produced at the end" nature of the report. `top_merchants` is `JSON` because it is a small, read-only, structured blob — a join table would be over-engineering for a top-3 list.
- **`date` is stored as an ISO string, not a SQL `DATE`.** Deliberate: the input is dirty and some values may be unparseable. Storing the normalised ISO string keeps cleaning logic in one place (the pipeline) and avoids a row insert failing on a bad date — robustness over premature typing.

### 2.3 Why these libraries / stack choices

| Choice | Why this over the alternative |
|---|---|
| **FastAPI** (vs Django REST) | Async-native, minimal boilerplate, and **automatic OpenAPI docs at `/docs`** — graders can exercise the API with zero curl. For a focused 4-endpoint service, DRF's batteries-included weight isn't needed. |
| **RQ** (vs Celery) | The spec allows either. RQ is simpler, has a smaller mental model, and its Redis-only design means fewer moving parts. For this workload (one task type, low volume) Celery's extra power is unnecessary complexity. |
| **Redis** | Doubles as the RQ broker. One dependency, two uses. |
| **PostgreSQL + SQLAlchemy 2.0** | Required by the spec. SQLAlchemy's typed `Mapped[]` models give compile-time-ish clarity and a clean `create_all()` bootstrap (no migration tool needed for a fresh-start assignment). |
| **Ollama (local `gemma3:4b`)** | Zero API keys, zero spend, fully offline — the truest reading of "no manual setup." Reached at `host.docker.internal` so the 3 GB model is **not** re-downloaded inside the image. |
| **`httpx`** | Modern HTTP client used for the Ollama calls; clean timeout handling for the retry logic. |
| **`pydantic-settings`** | 12-factor config: every setting overridable by env var, with typed defaults. |
| **`SimpleWorker`** | RQ's no-fork worker — portable across platforms and perfectly adequate for this load. |

### 2.4 Why the key design decisions

- **Asynchronous by necessity, not fashion.** Cleaning + anomaly math + several LLM calls (with retries) can take 60–90s. An HTTP request cannot block that long, so the work *must* move to a background worker and the client *must* poll. This is the core architectural driver and the reason Redis/RQ exist in the design.
- **The LLM does judgement, never arithmetic.** Totals, top merchants, dedup, and anomaly thresholds are computed in deterministic Python. The LLM only (a) categorises unknown merchants and (b) writes prose + a risk label. Models are unreliable at math, so they are never trusted with it — the numbers handed to the narrative call are pre-computed.
- **Batched LLM calls.** Classification sends ~15 rows per call, not one call per row (a hard spec requirement and an obvious cost/latency win).
- **Graceful degradation.** Every Ollama call retries 3× with exponential backoff. If it still fails, the batch is marked `llm_failed` and the narrative falls back to a deterministic template — **the job never fails because the LLM is down.** Robustness is a first-class feature, not an afterthought.
- **Idempotent-ish, inspectable state.** `init_db()` is safe to call repeatedly; both processes call it on boot. Every status transition is persisted, so a crash leaves a readable trail (`status=failed` + `error_message`).

---

## 3. The Request Lifecycle

Two journeys matter: **(A) submitting work** (write path) and **(B) retrieving results** (read path). They are decoupled — that decoupling *is* the architecture.

### 3.1 Write path — `POST /jobs/upload` → background processing → persistence

```mermaid
sequenceDiagram
    autonumber
    participant C as Client
    participant API as FastAPI (app.main)
    participant V as Shared volume
    participant DB as PostgreSQL
    participant R as Redis (RQ)
    participant W as Worker (process_job)
    participant O as Ollama (host)

    C->>API: POST /jobs/upload (multipart CSV)
    API->>API: validate .csv + header + non-empty
    API->>DB: INSERT Job(status=pending, row_count_raw)
    DB-->>API: job.id = 2
    API->>V: write /data/uploads/2.csv
    API->>R: enqueue process_job(2)
    API-->>C: 201 {job_id: 2, status: "pending"}  ⟵ returns immediately

    Note over R,W: ...later, asynchronously...
    R->>W: dequeue process_job(2)
    W->>DB: UPDATE Job status=processing
    W->>V: read /data/uploads/2.csv
    W->>W: (a) clean_rows() → 95 raw, 85 clean
    W->>W: (b) detect_anomalies() → is_anomaly flags
    W->>O: (c) classify_batch(~15 rows)  [retry x3]
    O-->>W: {results: [{index, category}, ...]}
    W->>O: (d) generate_narrative(stats)
    O-->>W: {narrative, risk_level}
    W->>DB: INSERT 85 Transaction rows
    W->>DB: INSERT JobSummary
    W->>DB: UPDATE Job status=completed, completed_at
```

**Step-by-step (write path), with the exact code touched:**

1. **Request arrives** at `upload_job()` in `app/main.py`. FastAPI parses the multipart `UploadFile`.
2. **Validation:** filename ends in `.csv`; the body decodes as UTF-8; the header contains the required columns; there is ≥1 data row. Any failure → `400` immediately, nothing is created.
3. **Create the Job:** a `Job` row is inserted with `status=pending` and `row_count_raw` (a quick `DictReader` count). The DB assigns `job.id`.
4. **Persist the bytes:** the raw CSV is written to the shared volume at `/data/uploads/{job.id}.csv`. The volume is mounted in *both* the API and worker containers, so the worker can read what the API wrote.
5. **Enqueue:** `task_queue.enqueue(process_job, job.id)` (from `app/queue.py`) pushes a message into Redis. Only the **job id** crosses the boundary — never the data.
6. **Return immediately:** the API responds `201 {job_id, status: "pending"}`. **The HTTP request is now complete** — total time is milliseconds. The heavy work has not started.

   *— boundary: the request is over; everything below runs in a different process —*

7. **Dequeue:** the RQ worker (`worker.py`, a loop over the same Redis queue) pulls the message and calls `process_job(2)` in `app/pipeline/tasks.py`.
8. **Mark processing:** opens a fresh DB session, sets `Job.status = processing`, commits (so a poll now reflects it).
9. **Read & clean (a):** reads the CSV from the volume, runs `clean_rows()` — normalises dates to ISO, strips `$`, uppercases status/currency, fills blank categories with `Uncategorised` (flagging them), and drops exact duplicates. Returns `(cleaned, raw_count)`.
10. **Detect anomalies (b):** `detect_anomalies()` computes each account's median and flags `amount > 3× median` and `USD on a domestic-only merchant`, writing `is_anomaly` + `anomaly_reason`.
11. **Classify (c):** `_classify_uncategorised()` batches the originally-blank-category rows (≤15/call) into `classify_batch()` → `_call_ollama()`, which **retries 3× with exponential backoff**. Success fills `llm_category`; total failure marks the batch `llm_failed=True` and continues.
12. **Narrate (d):** `_compute_stats()` calculates totals, top-3 merchants, and anomaly count *in Python*; `generate_narrative()` makes a **single** Ollama call for the prose + `risk_level`, with a deterministic fallback on failure.
13. **Persist results:** all `Transaction` rows and the `JobSummary` are inserted.
14. **Complete:** `Job.status = completed`, `completed_at` set, commit. If *anything* in 9–13 throws, the `except` block sets `status=failed` + `error_message` and the job is closed cleanly — one bad job never wedges the worker.

### 3.2 Read path — `GET /jobs/{id}/status` and `/results`

```mermaid
sequenceDiagram
    autonumber
    participant C as Client
    participant API as FastAPI (app.main)
    participant DB as PostgreSQL

    C->>API: GET /jobs/2/status
    API->>DB: SELECT Job WHERE id=2
    DB-->>API: Job(status=processing)
    API-->>C: {status: "processing", summary: null}

    Note over C,API: client polls every few seconds...

    C->>API: GET /jobs/2/status
    API->>DB: SELECT Job (+ summary)
    DB-->>API: Job(status=completed) + JobSummary
    API-->>C: {status: "completed", summary: {...}}

    C->>API: GET /jobs/2/results
    API->>DB: SELECT Job + Transactions + Summary
    alt status != completed
        API-->>C: 409 "results not ready"
    else completed
        API-->>C: {transactions[], spend_breakdown, summary}
    end
```

**Step-by-step (read path):**

1. **Poll status:** `job_status()` loads the `Job` by id (`404` if missing) and returns its current `status`. While `pending`/`processing`, `summary` is `null`. Once `completed`, the `JobSummary` is included via `_summary_stats()`. Shapes are enforced by `JobStatusResponse` in `app/schemas.py`.
2. **The 409 guard:** `job_results()` deliberately returns **`409 Conflict`** if the job isn't `completed` yet — results don't exist until the worker finishes. This is the contract that makes polling meaningful (you observed this exact `409` during testing before the job finished).
3. **Fetch results:** once `completed`, it selects the `Job`, all its `Transaction` rows, and the `JobSummary`, assembles a `spend_breakdown` + the full transaction list, and returns it as `JobResultsResponse`.
4. **List/filter:** `GET /jobs?status=` selects all jobs ordered by `created_at desc`, optionally filtered by the indexed `status` column (invalid status → `400`).

### 3.3 Why the read and write paths are separate

The client's `POST` returns in milliseconds; the actual processing happens later in a different process; the client discovers completion by polling. This decoupling is the entire reason the system uses a queue:

- **Responsiveness:** the API thread is never blocked on slow LLM calls.
- **Resilience:** a worker crash mid-job doesn't drop the client's connection or lose the request — the job record persists and its failure is recorded.
- **Scalability:** to handle more load you add worker containers; the API and queue are untouched.

---

## Appendix — Where each requirement lives

| Spec requirement | Implementation |
|---|---|
| `POST /jobs/upload` returns id immediately | `app/main.py::upload_job` |
| `GET /jobs/{id}/status` | `app/main.py::job_status` |
| `GET /jobs/{id}/results` | `app/main.py::job_results` (409 until done) |
| `GET /jobs?status=` | `app/main.py::list_jobs` |
| Async via job queue | `app/queue.py` + `worker.py` |
| (a) Cleaning | `app/pipeline/cleaning.py` |
| (b) Anomaly detection | `app/pipeline/anomaly.py` |
| (c) Batched LLM classification | `app/pipeline/llm.py::classify_batch` |
| (d) LLM narrative summary | `app/pipeline/llm.py::generate_narrative` |
| (e) Retry + graceful `llm_failed` | `app/pipeline/llm.py::_call_ollama` |
| Single `docker compose up` | `docker-compose.yml` |
| Data model | `app/models.py` |
