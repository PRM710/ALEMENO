"""Unit tests for step (b) anomaly detection."""
from app.pipeline.anomaly import detect_anomalies


def _row(amount, account, currency="INR", merchant="Amazon"):
    return {
        "amount": amount,
        "account_id": account,
        "currency": currency,
        "merchant": merchant,
    }


def test_statistical_outlier_flagged():
    rows = [
        _row(100, "ACC1"),
        _row(120, "ACC1"),
        _row(110, "ACC1"),
        _row(5000, "ACC1"),  # way over 3x median (~110)
    ]
    detect_anomalies(rows)
    assert rows[-1]["is_anomaly"] is True
    assert "median" in rows[-1]["anomaly_reason"]
    assert rows[0]["is_anomaly"] is False


def test_usd_on_domestic_merchant_flagged():
    rows = [_row(50, "ACC1", currency="USD", merchant="Swiggy")]
    detect_anomalies(rows)
    assert rows[0]["is_anomaly"] is True
    assert "domestic" in rows[0]["anomaly_reason"].lower()


def test_usd_on_global_merchant_not_flagged():
    rows = [
        _row(50, "ACC1", currency="USD", merchant="MakeMyTrip"),
        _row(60, "ACC1", currency="USD", merchant="MakeMyTrip"),
    ]
    detect_anomalies(rows)
    assert all(not r["is_anomaly"] for r in rows)
