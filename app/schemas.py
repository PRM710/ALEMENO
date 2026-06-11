"""Pydantic response schemas for the API (imported by main.py)."""
from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict


class JobListItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    filename: str
    status: str
    row_count_raw: int
    created_at: datetime


class SummaryStats(BaseModel):
    total_spend_inr: float
    total_spend_usd: float
    top_merchants: list | None = None
    anomaly_count: int
    narrative: str | None = None
    risk_level: str | None = None


class JobStatusResponse(BaseModel):
    id: int
    status: str
    row_count_raw: int
    row_count_clean: int
    error_message: str | None = None
    summary: SummaryStats | None = None


class TransactionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    txn_id: str | None = None
    date: str | None = None
    merchant: str | None = None
    amount: float | None = None
    currency: str | None = None
    status: str | None = None
    category: str | None = None
    account_id: str | None = None
    notes: str | None = None
    is_anomaly: bool
    anomaly_reason: str | None = None
    llm_category: str | None = None
    llm_failed: bool


class JobResultsResponse(BaseModel):
    id: int
    status: str
    filename: str
    row_count_raw: int
    row_count_clean: int
    summary: SummaryStats | None = None
    spend_breakdown: dict
    transactions: list[TransactionOut]


class UploadResponse(BaseModel):
    job_id: int
    status: str
    filename: str
    message: str
