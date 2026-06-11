"""Step (a): Data Cleaning.

Takes raw CSV rows (list of dicts from csv.DictReader) and returns cleaned rows:
  - dates normalised to ISO 8601 (YYYY-MM-DD)
  - currency symbols stripped from amount, parsed to float
  - status uppercased; currency uppercased
  - missing category -> 'Uncategorised' (and flagged so the LLM step can fill it)
  - exact duplicate rows removed

Pure functions only -> directly unit-testable (see tests/test_cleaning.py).
"""
from __future__ import annotations

from datetime import datetime
from typing import Iterable

UNCATEGORISED = "Uncategorised"

# Date formats actually present in the dataset.
_DATE_FORMATS = ("%d-%m-%Y", "%Y/%m/%d", "%Y-%m-%d")

# CSV columns, in order, used for exact-duplicate detection.
RAW_COLUMNS = (
    "txn_id",
    "date",
    "merchant",
    "amount",
    "currency",
    "status",
    "category",
    "account_id",
    "notes",
)


def normalise_date(value: str | None) -> str | None:
    """Return an ISO 8601 date string, or None if unparseable/empty."""
    if not value:
        return None
    raw = value.strip()
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(raw, fmt).date().isoformat()
        except ValueError:
            continue
    # Last resort: dateutil (kept defensive; dataset is covered by the formats above).
    try:
        from dateutil import parser as _dtparser

        return _dtparser.parse(raw, dayfirst=True).date().isoformat()
    except (ValueError, OverflowError, TypeError):
        return None


def normalise_amount(value: str | None) -> float | None:
    """Strip currency symbols / commas / whitespace and parse to float."""
    if value is None:
        return None
    cleaned = value.strip().lstrip("$").replace(",", "").strip()
    if not cleaned:
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


def _clean_str(value: str | None) -> str | None:
    if value is None:
        return None
    v = value.strip()
    return v or None


def clean_row(raw: dict) -> dict:
    """Normalise a single raw CSV row dict into a cleaned dict."""
    category = _clean_str(raw.get("category"))
    category_was_blank = category is None

    return {
        "txn_id": _clean_str(raw.get("txn_id")),
        "date": normalise_date(raw.get("date")),
        "merchant": _clean_str(raw.get("merchant")),
        "amount": normalise_amount(raw.get("amount")),
        "currency": (_clean_str(raw.get("currency")) or "").upper() or None,
        "status": (_clean_str(raw.get("status")) or "").upper() or None,
        "category": category or UNCATEGORISED,
        "account_id": _clean_str(raw.get("account_id")),
        "notes": _clean_str(raw.get("notes")),
        # Marks rows whose category came in blank -> candidates for LLM step (c).
        "needs_llm_category": category_was_blank,
    }


def _dedup_key(raw: dict) -> tuple:
    """Key for exact-duplicate detection across all original columns."""
    return tuple((raw.get(col) or "").strip() for col in RAW_COLUMNS)


def clean_rows(raw_rows: Iterable[dict]) -> tuple[list[dict], int]:
    """Clean all rows and drop exact duplicates.

    Returns (cleaned_rows, raw_count). Duplicates are detected on the raw values
    so two byte-identical CSV lines collapse to one.
    """
    seen: set[tuple] = set()
    cleaned: list[dict] = []
    raw_count = 0
    for raw in raw_rows:
        raw_count += 1
        key = _dedup_key(raw)
        if key in seen:
            continue
        seen.add(key)
        cleaned.append(clean_row(raw))
    return cleaned, raw_count
