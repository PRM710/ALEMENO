"""The RQ task: process_job(job_id).

Enqueued by main.py on upload; executed by the RQ worker. Runs the full
pipeline (clean -> detect anomalies -> LLM classify -> LLM narrative) and
persists Transaction + JobSummary rows, updating Job.status throughout.
"""
from __future__ import annotations

import csv
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from app.config import settings
from app.database import SessionLocal
from app.models import Job, JobStatus, JobSummary, Transaction
from app.pipeline.anomaly import detect_anomalies
from app.pipeline.cleaning import clean_rows
from app.pipeline.llm import LLMUnavailable, classify_batch, generate_narrative


def _read_csv(path: str) -> list[dict]:
    with open(path, newline="", encoding="utf-8-sig") as fh:
        return list(csv.DictReader(fh))


def _compute_stats(rows: list[dict]) -> dict:
    """Deterministic aggregates for the summary (not left to the LLM)."""
    total_inr = 0.0
    total_usd = 0.0
    merchant_counter: Counter[str] = Counter()
    anomaly_count = 0

    for r in rows:
        amt = r.get("amount") or 0.0
        cur = (r.get("currency") or "").upper()
        if cur == "INR":
            total_inr += amt
        elif cur == "USD":
            total_usd += amt
        if r.get("merchant"):
            merchant_counter[r["merchant"]] += 1
        if r.get("is_anomaly"):
            anomaly_count += 1

    top_merchants = [
        {"merchant": name, "count": count}
        for name, count in merchant_counter.most_common(3)
    ]
    return {
        "total_spend_inr": round(total_inr, 2),
        "total_spend_usd": round(total_usd, 2),
        "top_merchants": top_merchants,
        "anomaly_count": anomaly_count,
        "row_count_clean": len(rows),
    }


def _classify_uncategorised(rows: list[dict]) -> None:
    """Step (c): batch-classify rows whose category came in blank.

    Sets llm_category / llm_failed on the affected rows in place.
    """
    targets = [r for r in rows if r.get("needs_llm_category")]
    for r in targets:
        r.setdefault("llm_category", None)
        r.setdefault("llm_failed", False)

    batch_size = settings.llm_batch_size
    for start in range(0, len(targets), batch_size):
        batch = targets[start : start + batch_size]
        try:
            results = classify_batch(batch)
            for r in batch:
                cat = results.get(r["_idx"])
                if cat:
                    r["llm_category"] = cat
                    r["category"] = cat  # promote LLM answer to the effective category
                else:
                    r["llm_failed"] = True
        except LLMUnavailable:
            # Spec step (e): mark the batch llm_failed and continue (don't fail job).
            for r in batch:
                r["llm_failed"] = True


def process_job(job_id: int) -> None:
    session = SessionLocal()
    try:
        job = session.get(Job, job_id)
        if job is None:
            return

        job.status = JobStatus.processing
        session.commit()

        # --- (a) Clean ---
        # job.filename holds the original display name; the bytes live at a
        # deterministic path in the shared upload volume.
        raw_rows = _read_csv(_upload_path(job))
        cleaned, raw_count = clean_rows(raw_rows)
        for i, r in enumerate(cleaned):
            r["_idx"] = i

        # --- (b) Anomaly detection ---
        detect_anomalies(cleaned)

        # --- (c) LLM classification (batched, with retry/graceful-fail) ---
        _classify_uncategorised(cleaned)

        # --- (d) LLM narrative summary ---
        stats = _compute_stats(cleaned)
        narrative = generate_narrative(stats)

        # --- Persist transactions ---
        for r in cleaned:
            session.add(
                Transaction(
                    job_id=job.id,
                    txn_id=r.get("txn_id"),
                    date=r.get("date"),
                    merchant=r.get("merchant"),
                    amount=r.get("amount"),
                    currency=r.get("currency"),
                    status=r.get("status"),
                    category=r.get("category"),
                    account_id=r.get("account_id"),
                    notes=r.get("notes"),
                    is_anomaly=r.get("is_anomaly", False),
                    anomaly_reason=r.get("anomaly_reason"),
                    llm_category=r.get("llm_category"),
                    llm_failed=r.get("llm_failed", False),
                )
            )

        # --- Persist summary ---
        session.add(
            JobSummary(
                job_id=job.id,
                total_spend_inr=stats["total_spend_inr"],
                total_spend_usd=stats["total_spend_usd"],
                top_merchants=stats["top_merchants"],
                anomaly_count=stats["anomaly_count"],
                narrative=narrative["narrative"],
                risk_level=narrative["risk_level"],
            )
        )

        job.row_count_raw = raw_count
        job.row_count_clean = len(cleaned)
        job.status = JobStatus.completed
        job.completed_at = datetime.now(timezone.utc)
        session.commit()

    except Exception as exc:  # noqa: BLE001 - record any failure on the job
        session.rollback()
        job = session.get(Job, job_id)
        if job is not None:
            job.status = JobStatus.failed
            job.error_message = f"{type(exc).__name__}: {exc}"
            session.commit()
        raise
    finally:
        session.close()


def _upload_path(job: Job) -> str:
    return str(Path(settings.upload_dir) / f"{job.id}.csv")
