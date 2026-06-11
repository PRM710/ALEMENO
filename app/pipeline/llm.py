"""Steps (c) & (d): LLM classification + narrative, via Ollama.

Design notes:
  - Batched classification: one LLM call handles up to `llm_batch_size` rows,
    never one call per row (spec requirement).
  - Retry with exponential backoff up to `llm_max_retries` (spec step e).
  - On exhausted retries we DO NOT crash the job. Classification batches are
    marked llm_failed; the narrative falls back to a deterministic summary.
  - Ollama is forced into JSON mode (`format: "json"`) for parseable output.
"""
from __future__ import annotations

import json
import time
from typing import Any

import httpx

from app.config import settings

VALID_CATEGORIES = [
    "Food",
    "Shopping",
    "Travel",
    "Transport",
    "Utilities",
    "Cash Withdrawal",
    "Entertainment",
    "Other",
]


class LLMUnavailable(Exception):
    """Raised when all retries against Ollama are exhausted."""


def _call_ollama(prompt: str) -> str:
    """Single Ollama chat call returning the raw text content (JSON string).

    Retries with exponential backoff. Raises LLMUnavailable if all attempts fail.
    """
    url = f"{settings.ollama_base_url}/api/chat"
    payload = {
        "model": settings.ollama_model,
        "messages": [{"role": "user", "content": prompt}],
        "stream": False,
        "format": "json",
        "options": {"temperature": 0},
    }

    last_err: Exception | None = None
    for attempt in range(settings.llm_max_retries):
        try:
            with httpx.Client(timeout=settings.ollama_timeout) as client:
                resp = client.post(url, json=payload)
                resp.raise_for_status()
                data = resp.json()
                return data["message"]["content"]
        except Exception as exc:  # noqa: BLE001 - retry on any transport/HTTP error
            last_err = exc
            if attempt < settings.llm_max_retries - 1:
                time.sleep(settings.llm_backoff_base * (2 ** attempt))
    raise LLMUnavailable(str(last_err))


def _coerce_category(value: Any) -> str:
    if isinstance(value, str):
        for cat in VALID_CATEGORIES:
            if value.strip().lower() == cat.lower():
                return cat
    return "Other"


def classify_batch(rows: list[dict]) -> dict[int, str]:
    """Classify one batch. Returns {row_index: category}.

    Each input row must carry an "_idx" key (stable index into the full list).
    Raises LLMUnavailable on failure so the caller can mark the batch llm_failed.
    """
    items = [
        {
            "index": r["_idx"],
            "merchant": r.get("merchant"),
            "amount": r.get("amount"),
            "currency": r.get("currency"),
            "notes": r.get("notes"),
        }
        for r in rows
    ]
    prompt = (
        "You are a financial transaction classifier. Assign each transaction to "
        "exactly one category from this list:\n"
        f"{', '.join(VALID_CATEGORIES)}.\n\n"
        "Respond ONLY with JSON of the form "
        '{\"results\": [{\"index\": <int>, \"category\": \"<one category>\"}, ...]} '
        "with one entry per input transaction.\n\n"
        f"Transactions:\n{json.dumps(items, ensure_ascii=False)}"
    )

    raw = _call_ollama(prompt)
    parsed = json.loads(raw)
    results = parsed.get("results", []) if isinstance(parsed, dict) else []

    out: dict[int, str] = {}
    for entry in results:
        try:
            idx = int(entry["index"])
        except (KeyError, TypeError, ValueError):
            continue
        out[idx] = _coerce_category(entry.get("category"))
    return out


def generate_narrative(stats: dict) -> dict:
    """Step (d): single LLM call producing the narrative + risk_level.

    `stats` holds the deterministically-computed aggregates (we don't trust the
    model for arithmetic). Returns a dict with at least narrative + risk_level.
    On failure, returns a deterministic fallback (never raises).
    """
    prompt = (
        "You are a financial analyst. Given these pre-computed statistics about a "
        "batch of transactions, write a concise 2-3 sentence spending narrative and "
        "assign an overall risk_level of exactly 'low', 'medium', or 'high' "
        "(base risk on the proportion and size of anomalies).\n\n"
        "Respond ONLY with JSON: "
        '{\"narrative\": \"<2-3 sentences>\", \"risk_level\": \"low|medium|high\"}.\n\n'
        f"Statistics:\n{json.dumps(stats, ensure_ascii=False)}"
    )
    try:
        raw = _call_ollama(prompt)
        parsed = json.loads(raw)
        narrative = str(parsed.get("narrative", "")).strip()
        risk = str(parsed.get("risk_level", "")).strip().lower()
        if risk not in {"low", "medium", "high"}:
            risk = _heuristic_risk(stats)
        if not narrative:
            narrative = _heuristic_narrative(stats)
        return {"narrative": narrative, "risk_level": risk, "llm_failed": False}
    except (LLMUnavailable, json.JSONDecodeError, KeyError, TypeError):
        return {
            "narrative": _heuristic_narrative(stats),
            "risk_level": _heuristic_risk(stats),
            "llm_failed": True,
        }


def _heuristic_risk(stats: dict) -> str:
    total = max(stats.get("row_count_clean", 0), 1)
    ratio = stats.get("anomaly_count", 0) / total
    if ratio >= 0.15:
        return "high"
    if ratio >= 0.05:
        return "medium"
    return "low"


def _heuristic_narrative(stats: dict) -> str:
    top = stats.get("top_merchants", [])
    top_names = ", ".join(m.get("merchant", "?") for m in top[:3]) if top else "n/a"
    return (
        f"Processed {stats.get('row_count_clean', 0)} transactions totalling "
        f"INR {stats.get('total_spend_inr', 0):.2f} and USD {stats.get('total_spend_usd', 0):.2f}. "
        f"Top merchants: {top_names}. "
        f"{stats.get('anomaly_count', 0)} anomalies were flagged."
    )
