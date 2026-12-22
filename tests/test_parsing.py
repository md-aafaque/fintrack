import csv
from datetime import date

import pytest

from fintrack.demo import DEMO_FILES, statement_transactions, write_csv
from fintrack.parsing import PasswordRequired, parse_statement
from fintrack.parsing.grid import classify_header, map_header

TRUTH = statement_transactions()


def truth_slice(start, end):
    return [t for t in TRUTH if start <= t.date <= end]


@pytest.mark.parametrize("name, writer, start, end", DEMO_FILES, ids=[f[0] for f in DEMO_FILES])
def test_every_format_parses_exactly(demo_files, name, writer, start, end):
    stmt = parse_statement(demo_files[name])
    expected = truth_slice(start, end)
    assert stmt.verified, (stmt.method, stmt.chain_breaks[:5], stmt.warnings)
    assert stmt.account == "KOTAK-4321"
    assert (stmt.period_start, stmt.period_end) == (start, end)
    assert len(stmt.txns) == len(expected)
    got = [(t.date, t.amount, t.balance) for t in stmt.txns]
    assert got == [(t.date, t.amount, t.balance) for t in expected]
    # narrations survive (PDF wrapping may add spaces, never lose characters)
    for t, e in zip(stmt.txns, expected):
        assert t.narration.replace(" ", "") == e.narration.replace(" ", "")


def test_pdf_strategies(demo_files):
    assert parse_statement(demo_files["2025 Oct-Dec.pdf"]).method == "pdf-lines"
    assert parse_statement(demo_files["2026 Jan-Mar.pdf"]).method == "pdf-words"


def test_newest_first_statement_is_reordered(tmp_path):
    src = tmp_path / "a.csv"
    write_csv(src, TRUTH, date(2025, 4, 1), date(2025, 4, 30))
    lines = src.read_text(encoding="utf-8").splitlines()
    header_at = next(i for i, l in enumerate(lines) if l.startswith("Sl. No."))
    body_end = next(i for i in range(header_at + 1, len(lines)) if not lines[i].strip())
    rev = lines[: header_at + 1] + lines[header_at + 1: body_end][::-1] + lines[body_end:]
    dst = tmp_path / "rev.csv"
    dst.write_text("\n".join(rev), encoding="utf-8")
    stmt = parse_statement(dst)
    assert stmt.verified
    assert [t.balance for t in stmt.txns] == [t.balance for t in truth_slice(date(2025, 4, 1), date(2025, 4, 30))]


def test_tampered_amount_is_caught(tmp_path):
    src = tmp_path / "t.csv"
    write_csv(src, TRUTH, date(2025, 4, 1), date(2025, 4, 30))
    rows = list(csv.reader(src.open(encoding="utf-8")))
    i = next(i for i, r in enumerate(rows) if r and r[0] == "5")
    rows[i][4] = f"{float(rows[i][4]) + 9:.2f}"  # a misread digit
    with src.open("w", newline="", encoding="utf-8") as fh:
        csv.writer(fh).writerows(rows)
    stmt = parse_statement(src)
    assert not stmt.verified
    assert 4 in stmt.chain_breaks


def test_password_protected_pdf(tmp_path):
    from reportlab.lib.pdfencrypt import StandardEncryption
    from reportlab.pdfgen import canvas

    path = tmp_path / "locked.pdf"
    c = canvas.Canvas(str(path), encrypt=StandardEncryption("secret", canPrint=1))
    y = 800
    for line in ["Account No: XXXXXX9999", "Date  Narration  Withdrawal (Dr.)  Deposit (Cr.)  Balance"]:
        c.drawString(40, y, line)
        y -= 14
    c.save()
    with pytest.raises(PasswordRequired):
        parse_statement(path)


@pytest.mark.parametrize("text, field", [
    ("Txn Date", "date"), ("Value Date", "value_date"), ("Transaction Details", "narration"),
    ("Chq / Ref number", "ref"), ("Withdrawal (Dr.)", "debit"), ("Deposit (Cr.)", "credit"),
    ("Debit", "debit"), ("Credit", "credit"), ("Dr / Cr", "drcr_or_amount"), ("Balance (INR)", "balance"),
    ("Closing Balance", "balance"), ("Amount", "amount"), ("Cheque/Reference#", "ref"), ("Sl. No.", "serial"),
    ("Particulars", "narration"), ("UPI/SWIGGY/123", None),
])
def test_header_classification(text, field):
    assert classify_header(text) == field


def test_kotak_csv_header_with_two_drcr_columns():
    m = map_header(["Sl. No.", "Date", "Description", "Chq / Ref number", "Amount", "Dr / Cr", "Balance", "Dr / Cr"])
    assert m["drcr_or_amount"] == 5 and m["balance_drcr"] == 7 and m["amount"] == 4


def test_non_header_rows_are_not_headers():
    assert map_header(["01-04-2025", "UPI/SWIGGY/1/UPI", "", "250.00", "", "1,000.00"]) is None
    assert map_header(["Statement Date", "01-04-2025"]) is None
