"""Unit tests for step (a) data cleaning -- pure functions, no DB/LLM needed."""
from app.pipeline.cleaning import (
    UNCATEGORISED,
    clean_row,
    clean_rows,
    normalise_amount,
    normalise_date,
)


def test_normalise_date_dd_mm_yyyy():
    assert normalise_date("04-09-2024") == "2024-09-04"


def test_normalise_date_yyyy_slash_mm_dd():
    assert normalise_date("2024/02/05") == "2024-02-05"


def test_normalise_date_iso_passthrough():
    assert normalise_date("2024-07-15") == "2024-07-15"


def test_normalise_date_blank():
    assert normalise_date("") is None
    assert normalise_date(None) is None


def test_normalise_amount_strips_dollar():
    assert normalise_amount("$11325.79") == 11325.79


def test_normalise_amount_plain():
    assert normalise_amount("6874.1") == 6874.1


def test_normalise_amount_blank():
    assert normalise_amount("") is None


def test_clean_row_uppercases_status_and_currency():
    row = clean_row(
        {
            "txn_id": "TXN1",
            "date": "2024/01/04",
            "merchant": "Swiggy",
            "amount": "$100",
            "currency": "inr",
            "status": "success",
            "category": "",
            "account_id": "ACC001",
            "notes": "",
        }
    )
    assert row["status"] == "SUCCESS"
    assert row["currency"] == "INR"
    assert row["category"] == UNCATEGORISED
    assert row["needs_llm_category"] is True


def test_clean_rows_removes_exact_duplicates():
    raw = [
        {"txn_id": "TXN1", "date": "04-09-2024", "merchant": "A", "amount": "10",
         "currency": "INR", "status": "SUCCESS", "category": "Food",
         "account_id": "ACC1", "notes": ""},
        {"txn_id": "TXN1", "date": "04-09-2024", "merchant": "A", "amount": "10",
         "currency": "INR", "status": "SUCCESS", "category": "Food",
         "account_id": "ACC1", "notes": ""},  # exact duplicate
        {"txn_id": "TXN2", "date": "04-09-2024", "merchant": "B", "amount": "20",
         "currency": "INR", "status": "SUCCESS", "category": "Food",
         "account_id": "ACC1", "notes": ""},
    ]
    cleaned, raw_count = clean_rows(raw)
    assert raw_count == 3
    assert len(cleaned) == 2
