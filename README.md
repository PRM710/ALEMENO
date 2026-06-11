# AI-Powered Transaction Processing Pipeline

A backend that ingests a messy CSV of financial transactions, processes it
**asynchronously** through a job queue, uses a **local LLM (Ollama)** to classify
transactions and flag anomalies, and exposes results through a **polling API**.

Built with **FastAPI + PostgreSQL + RQ + Redis + Docker**, per the assignment's
required stack. The whole system starts with a single `docker compose up`.

---

## Architecture

```
                 POST /jobs/upload
   client  ───────────────────────────►  FastAPI (api)
      ▲                                      │  save CSV to shared volume
      │  GET /jobs/{id}/status (poll)        │  create Job(pending)
      │                                      ▼
      │                                  enqueue ──►  Redis  ──►  RQ worker
      │                                                              │
      └──────────  results in DB  ◄────────  PostgreSQL  ◄───────────┘
                                                  ▲
                                       worker runs the pipeline:
                                       clean → anomalies → LLM classify
                                       → LLM narrative  (Ollama on host)
```

Four containers start together: **api**, **worker**, **redis**, **postgres**.
Ollama runs on the **host** and is reached at `host.docker.internal:11434`
(so the 3 GB model is not re-downloaded inside Docker).

---

## Quick start

### Prerequisites
- Docker + Docker Compose
- [Ollama](https://ollama.com) running on the host with a model pulled:
  ```bash
  ollama pull gemma3:4b
  ```

### Run
```bash
docker compose up --build
```
That's it — no manual migrations or setup. The API is at **http://localhost:8000**
(interactive docs at **http://localhost:8000/docs**).

> If your model name differs, set it before starting:
> `OLLAMA_MODEL=mistral docker compose up --build`
> If Ollama is unreachable, the pipeline still completes and marks the affected
> work `llm_failed` (graceful degradation, per spec step e).

---

## API

| Method & path | Description |
|---|---|
| `POST /jobs/upload` | Upload a CSV (multipart `file`). Validates it, creates a `Job(pending)`, enqueues processing, returns `job_id` immediately. |
| `GET /jobs/{job_id}/status` | Returns `pending` / `processing` / `completed` / `failed`. Includes a `summary` once completed. |
| `GET /jobs/{job_id}/results` | Full results: every cleaned transaction, spend breakdown, and the LLM narrative. `409` until completed. |
| `GET /jobs?status=` | Lists all jobs (filename, status, row count, created_at). Optional `?status=` filter. |

### Example
```bash
# 1. Upload
curl -F "file=@transactions.csv" http://localhost:8000/jobs/upload
# -> {"job_id": 1, "status": "pending", ...}

# 2. Poll
curl http://localhost:8000/jobs/1/status
# -> {"status": "processing", ...} then {"status": "completed", "summary": {...}}

# 3. Results
curl http://localhost:8000/jobs/1/results

# 4. List completed jobs
curl "http://localhost:8000/jobs?status=completed"
```

---

## The processing pipeline (worker)

Executed in order by the worker for each dequeued job:

**(a) Data cleaning** — `app/pipeline/cleaning.py`
- Dates → ISO 8601 (handles `DD-MM-YYYY`, `YYYY/MM/DD`, `YYYY-MM-DD`)
- `$` prefix stripped from amounts; parsed to float
- `status` and `currency` uppercased
- Missing `category` → `Uncategorised` (and flagged for the LLM step)
- Exact duplicate rows removed

**(b) Anomaly detection** — `app/pipeline/anomaly.py`
- Statistical outlier: `amount > 3 × the account's median`
- Currency anomaly: `USD` on a domestic-only merchant (Swiggy, Ola, IRCTC, …)

**(c) LLM classification** — `app/pipeline/llm.py`
- Only for rows that arrived without a category
- **Batched** (default 15 rows/call) — never one call per row
- Ollama JSON mode for parseable output

**(d) LLM narrative summary** — single call → JSON with spend by currency,
top 3 merchants, anomaly count, a 2–3 sentence narrative, and `risk_level`
(`low`/`medium`/`high`). Aggregates are computed deterministically in code;
the LLM only writes the prose and risk judgement.

**(e) Retry logic** — every Ollama call retries up to 3× with exponential
backoff. On exhaustion, the affected classification batch is marked
`llm_failed` and the narrative falls back to a deterministic summary —
**the job never fails because of the LLM**.

---

## Data model

| Table | Key fields |
|---|---|
| `jobs` | id, filename, status, row_count_raw, row_count_clean, created_at, completed_at, error_message |
| `transactions` | id, job_id (FK), txn_id, date, merchant, amount, currency, status, category, account_id, notes, is_anomaly, anomaly_reason, llm_category, llm_failed |
| `job_summaries` | id, job_id (FK), total_spend_inr, total_spend_usd, top_merchants (JSON), anomaly_count, narrative, risk_level |

---

## Project layout

```
app/
  config.py            # env-driven settings
  database.py          # SQLAlchemy engine/session, init_db
  models.py            # Job, Transaction, JobSummary
  schemas.py           # Pydantic response models
  queue.py             # RQ queue + Redis connection
  main.py              # FastAPI app (the 4 endpoints)
  pipeline/
    cleaning.py        # step (a)
    anomaly.py         # step (b)
    llm.py             # steps (c) + (d), Ollama client, retries
    tasks.py           # process_job orchestrator (the RQ task)
worker.py              # RQ worker entrypoint
tests/                 # unit tests for cleaning + anomaly logic
Dockerfile
docker-compose.yml
```

---

## Tests

Pure-function unit tests for the cleaning and anomaly logic:
```bash
pip install -r requirements.txt
pytest -q
```

---

## Configuration

All settings have defaults (see `app/config.py`); override via env vars:

| Variable | Default | Purpose |
|---|---|---|
| `DATABASE_URL` | `postgresql+psycopg2://postgres:postgres@postgres:5432/transactions` | Postgres DSN |
| `REDIS_URL` | `redis://redis:6379/0` | Redis / RQ broker |
| `OLLAMA_BASE_URL` | `http://host.docker.internal:11434` | Host Ollama endpoint |
| `OLLAMA_MODEL` | `gemma3:4b` | Local model name |
| `LLM_BATCH_SIZE` | `15` | Rows per classification call |
| `LLM_MAX_RETRIES` | `3` | Retry attempts per LLM call |
