from datetime import date
from decimal import Decimal

from invoiceflow.normalize import (detect_number_format, duplicate_key_number, normalize_terms, parse_date,
                                   parse_number)


def test_number_formats_detected_from_document():
    assert detect_number_format(["12.000,00", "1.200,00"])[0] == "EU"
    assert detect_number_format(["$14,860.00", "2,500.00"])[0] == "US"
    assert detect_number_format(["1.234,56", "1,234.56"])[0] is None   # conflicting -> no guess


def test_parse_number_respects_format():
    assert parse_number("12.000,00", "EU")[0] == Decimal("12000.00")
    assert parse_number("$14,860.00", "US")[0] == Decimal("14860.00")
    assert parse_number("1,234", None)[0] is None       # ambiguous on its own: refuse to guess
    assert parse_number("12.50", None)[0] == Decimal("12.50")


def test_dates():
    assert parse_date("03.11.2026", None)[0] == date(2026, 11, 3)
    assert parse_date("11/18/2026", None)[0] == date(2026, 11, 18)
    assert parse_date("Nov 03, 2026", None)[0] == date(2026, 11, 3)
    d, note, assumed = parse_date("03/04/2026", None)
    assert d is None and "ambiguous" in note
    d, _, assumed = parse_date("03/04/2026", "EU")
    assert d == date(2026, 4, 3) and assumed


def test_terms_and_duplicate_key():
    assert normalize_terms("Net 30")[0] == "NET30"
    assert normalize_terms("30 days net")[0] == "NET30"
    assert duplicate_key_number("inv 2026/1001") == duplicate_key_number("INV-2026-1001") == "INV20261001"


def test_impossible_dates_are_rejected_not_crashing():
    assert parse_date("31/31/2026", None)[0] is None
    assert parse_date("30.02.2026", None)[0] is None
