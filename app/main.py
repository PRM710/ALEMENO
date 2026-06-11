"""FastAPI application exposing the 4 assignment endpoints.

  POST /jobs/upload          -> accept CSV, create Job(pending), enqueue, return id
  GET  /jobs/{id}/status     -> pending|processing|completed|failed (+summary)
  GET  /jobs/{id}/results    -> transactions + spend breakdown + narrative
  GET  /jobs?status=         -> list jobs, optional status filter
"""
from __future__ import annotations

import csv
import io
from pathlib import Path

from fastapi import Depends, FastAPI, File, HTTPException, Query, UploadFile
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.database import SessionLocal, init_db
from app.models import Job, JobStatus, Transaction
from app.pipeline.tasks import process_job
from app.queue import task_queue
from app.schemas import (
    JobListItem,
    JobResultsResponse,
    JobStatusResponse,
    SummaryStats,
    TransactionOut,
    UploadResponse,
)

app = FastAPI(title="AI-Powered Transaction Processing Pipeline", version="1.0.0")


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@app.on_event("startup")
def _startup() -> None:
    Path(settings.upload_dir).mkdir(parents=True, exist_ok=True)
    init_db()


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.post("/jobs/upload", response_model=UploadResponse, status_code=201)
async def upload_job(file: UploadFile = File(...), db: Session = Depends(get_db)):
    if not file.filename or not file.filename.lower().endswith(".csv"):
        raise HTTPException(status_code=400, detail="A .csv file is required.")

    content = await file.read()
    # Validate it parses as CSV with the expected header.
    try:
        text = content.decode("utf-8-sig")
        reader = csv.DictReader(io.StringIO(text))
        header = reader.fieldnames or []
        row_count = sum(1 for _ in reader)
    except Exception:  # noqa: BLE001
        raise HTTPException(status_code=400, detail="File is not valid UTF-8 CSV.")

    required = {"txn_id", "date", "merchant", "amount", "currency", "status", "account_id"}
    if not required.issubset({h.strip() for h in header}):
        raise HTTPException(
            status_code=400,
            detail=f"CSV missing required columns. Found header: {header}",
        )
    if row_count == 0:
        raise HTTPException(status_code=400, detail="CSV has no data rows.")

    job = Job(filename=file.filename, status=JobStatus.pending, row_count_raw=row_count)
    db.add(job)
    db.commit()
    db.refresh(job)

    # Persist the raw bytes to the shared volume for the worker to read.
    Path(settings.upload_dir).mkdir(parents=True, exist_ok=True)
    (Path(settings.upload_dir) / f"{job.id}.csv").write_bytes(content)

    task_queue.enqueue(process_job, job.id, job_timeout=600)

    return UploadResponse(
        job_id=job.id,
        status=job.status.value,
        filename=job.filename,
        message="Job accepted and queued for processing.",
    )


def _summary_stats(job: Job) -> SummaryStats | None:
    if job.summary is None:
        return None
    s = job.summary
    return SummaryStats(
        total_spend_inr=s.total_spend_inr,
        total_spend_usd=s.total_spend_usd,
        top_merchants=s.top_merchants,
        anomaly_count=s.anomaly_count,
        narrative=s.narrative,
        risk_level=s.risk_level,
    )


@app.get("/jobs/{job_id}/status", response_model=JobStatusResponse)
def job_status(job_id: int, db: Session = Depends(get_db)):
    job = db.get(Job, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found.")
    return JobStatusResponse(
        id=job.id,
        status=job.status.value,
        row_count_raw=job.row_count_raw,
        row_count_clean=job.row_count_clean,
        error_message=job.error_message,
        summary=_summary_stats(job) if job.status == JobStatus.completed else None,
    )


@app.get("/jobs/{job_id}/results", response_model=JobResultsResponse)
def job_results(job_id: int, db: Session = Depends(get_db)):
    job = db.get(Job, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found.")
    if job.status != JobStatus.completed:
        raise HTTPException(
            status_code=409,
            detail=f"Job is '{job.status.value}', results not ready.",
        )

    txns = db.scalars(
        select(Transaction).where(Transaction.job_id == job.id).order_by(Transaction.id)
    ).all()

    summary = _summary_stats(job)
    spend_breakdown = {
        "total_spend_inr": summary.total_spend_inr if summary else 0.0,
        "total_spend_usd": summary.total_spend_usd if summary else 0.0,
        "top_merchants": summary.top_merchants if summary else [],
        "anomaly_count": summary.anomaly_count if summary else 0,
    }

    return JobResultsResponse(
        id=job.id,
        status=job.status.value,
        filename=job.filename,
        row_count_raw=job.row_count_raw,
        row_count_clean=job.row_count_clean,
        summary=summary,
        spend_breakdown=spend_breakdown,
        transactions=[TransactionOut.model_validate(t) for t in txns],
    )


@app.get("/jobs", response_model=list[JobListItem])
def list_jobs(
    status: str | None = Query(default=None),
    db: Session = Depends(get_db),
):
    stmt = select(Job).order_by(Job.created_at.desc())
    if status is not None:
        try:
            stmt = stmt.where(Job.status == JobStatus(status.lower()))
        except ValueError:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid status. Use one of: {[s.value for s in JobStatus]}",
            )
    jobs = db.scalars(stmt).all()
    return [JobListItem.model_validate(j) for j in jobs]
