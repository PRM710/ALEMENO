"""Step (b): Anomaly Detection.

Two rules from the spec:
  1. Statistical outlier: amount > 3x the median amount for that account_id.
  2. Currency anomaly: currency is USD but the merchant is a domestic-only brand.

Mutates each cleaned row dict in place, adding `is_anomaly` and `anomaly_reason`.
Pure function over the row list -> unit-testable (see tests/test_anomaly.py).
"""
from __future__ import annotations

from collections import defaultdict
from statistics import median

# Brands that operate only in India -> a USD charge is suspicious.
DOMESTIC_ONLY_MERCHANTS = {
    "swiggy",
    "zomato",
    "ola",
    "irctc",
    "jio recharge",
    "hdfc atm",
    "bookmyshow",
    "flipkart",
}

OUTLIER_MULTIPLIER = 3.0


def _account_medians(rows: list[dict]) -> dict[str, float]:
    amounts: dict[str, list[float]] = defaultdict(list)
    for row in rows:
        acct = row.get("account_id")
        amt = row.get("amount")
        if acct and amt is not None:
            amounts[acct].append(amt)
    return {acct: median(vals) for acct, vals in amounts.items() if vals}


def detect_anomalies(rows: list[dict]) -> list[dict]:
    """Annotate rows with is_anomaly / anomaly_reason. Returns the same list."""
    medians = _account_medians(rows)

    for row in rows:
        reasons: list[str] = []

        amt = row.get("amount")
        acct = row.get("account_id")
        med = medians.get(acct) if acct else None
        if amt is not None and med is not None and med > 0 and amt > OUTLIER_MULTIPLIER * med:
            reasons.append(
                f"Amount {amt:.2f} exceeds 3x account median ({med:.2f}) for {acct}"
            )

        currency = (row.get("currency") or "").upper()
        merchant = (row.get("merchant") or "").strip().lower()
        if currency == "USD" and merchant in DOMESTIC_ONLY_MERCHANTS:
            reasons.append(
                f"Currency USD on domestic-only merchant '{row.get('merchant')}'"
            )

        row["is_anomaly"] = bool(reasons)
        row["anomaly_reason"] = "; ".join(reasons) if reasons else None

    return rows
