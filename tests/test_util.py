from datetime import date, datetime

import pytest

from fintrack.util import fmt_compact, fmt_inr, fy_label, group_indian, parse_amount, parse_date


@pytest.mark.parametrize("raw, expected", [
    ("1,23,456.78", (12345678, None)),
    ("1234.00 Cr", (123400, "cr")),
    ("1,234.00(Dr)", (123400, "dr")),
    ("1234.00CR", (123400, "cr")),
    ("Dr 500", (50000, "dr")),
    ("(500.00)", (-50000, None)),
    ("-2,000.50", (-200050, None)),
    ("₹ 1,000", (100000, None)),
    ("Rs. 99.9", (9990, None)),
    (1234.5, (123450, None)),
    (0.1 + 0.2, (30, None)),
    ("-", (None, None)),
    ("", (None, None)),
    ("UPI/ABC", (None, None)),
    (None, (None, None)),
])
def test_parse_amount(raw, expected):
    assert parse_amount(raw) == expected


@pytest.mark.parametrize("raw", [
    "01-04-2025", "01/04/2025", "01-04-25", "1 Apr 2025", "01-APR-2025", "01 Apr, 2025", "2025-04-01",
    "Apr 01, 2025", "01.04.2025", "01-04-2025 10:15:02", "1 April 2025", datetime(2025, 4, 1, 9, 30),
    date(2025, 4, 1), 45748, 45748.0,
])
def test_parse_date(raw):
    assert parse_date(raw) == date(2025, 4, 1)


def test_parse_date_rejects_non_dates():
    assert parse_date("UPI/412345678901/x") is None
    assert parse_date("") is None
    assert parse_date(12.0) is None
    assert parse_date("1 Sept 2025") == date(2025, 9, 1)


def test_indian_formatting():
    assert group_indian(12345678) == "1,23,45,678"
    assert group_indian(999) == "999"
    assert fmt_inr(12345678.9) == "₹1,23,45,679"
    assert fmt_inr(-500) == "-₹500"
    assert fmt_inr(1234.5, decimals=2) == "₹1,234.50"
    assert fmt_inr(250, signed=True) == "+₹250"
    assert fmt_compact(950) == "₹950"
    assert fmt_compact(12500) == "₹12.5K"
    assert fmt_compact(125000) == "₹1.25L"
    assert fmt_compact(12500000) == "₹1.25Cr"
    assert fmt_compact(-2000) == "-₹2K"


def test_fy_label():
    assert fy_label(date(2026, 11, 15)) == "FY2026-27"
    assert fy_label(date(2026, 3, 31)) == "FY2025-26"
    assert fy_label(date(2026, 4, 1)) == "FY2026-27"
