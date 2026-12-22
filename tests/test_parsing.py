import csv
from datetime import date

import pytest

from conftest import lock_pdfs
from fintrack.demo import DEMO_FILES, statement_transactions, write_csv, write_pdf_plain, write_pdf_ruled, write_xlsx
from fintrack.parsing import PasswordRequired, find_bank, parse_statement
from fintrack.parsing.grid import classify_header, map_header

TRUTH = statement_transactions()


def truth_slice(start, end):
    return [t for t in TRUTH if start <= t.date <= end]


def figures(txns):
    return [(t.date, t.amount, t.balance) for t in txns]


@pytest.mark.parametrize("name, writer, start, end", DEMO_FILES, ids=[f[0] for f in DEMO_FILES])
def test_every_format_parses_exactly(demo_files, name, writer, start, end):
    stmt = parse_statement(demo_files[name])
    expected = truth_slice(start, end)
    assert stmt.verified, (stmt.method, stmt.chain_breaks[:5], stmt.warnings)
    assert stmt.account == "KOTAK-4321"
    assert (stmt.period_start, stmt.period_end) == (start, end)
    assert len(stmt.txns) == len(expected)
    assert figures(stmt.txns) == figures(expected)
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


def test_binary_xls_parses_exactly(tmp_path):
    """The old Excel format itself; the demo's .xls is HTML, which banks also save under that name."""
    import openpyxl
    import xlwt

    start, end = date(2025, 7, 1), date(2025, 9, 30)
    write_xlsx(tmp_path / "a.xlsx", TRUTH, start, end)
    book = xlwt.Workbook()
    sheet = book.add_sheet("Statement")
    as_date = xlwt.easyxf(num_format_str="DD/MM/YYYY")
    for r, row in enumerate(openpyxl.load_workbook(tmp_path / "a.xlsx").active.iter_rows()):
        for c, cell in enumerate(row):
            if cell.is_date:
                sheet.write(r, c, cell.value, as_date)
            elif cell.value is not None:
                sheet.write(r, c, cell.value)
    book.save(str(tmp_path / "a.xls"))
    stmt = parse_statement(tmp_path / "a.xls")
    assert stmt.method == "xls:Statement" and stmt.verified
    assert figures(stmt.txns) == figures(truth_slice(start, end))


@pytest.mark.parametrize("writer", [write_pdf_ruled, write_pdf_plain])
def test_password_protected_pdf(tmp_path, monkeypatch, writer):
    lock_pdfs(monkeypatch, "secret")
    start, end = date(2025, 7, 1), date(2025, 9, 30)
    path = tmp_path / "locked.pdf"
    writer(path, TRUTH, start, end)
    for password, message in ((None, "this PDF is password-protected"), ("wrong", "wrong password")):
        with pytest.raises(PasswordRequired, match=message):
            parse_statement(path, password)
    stmt = parse_statement(path, "secret")
    assert stmt.verified
    assert figures(stmt.txns) == figures(truth_slice(start, end))
    monkeypatch.setenv("FIN_PDF_PASSWORD", "of the bank")
    with pytest.raises(PasswordRequired, match="wrong password"):
        parse_statement(path)
    monkeypatch.setenv("FIN_PDF_PASSWORD_CARD", "secret")  # every variable that starts like that is tried
    assert parse_statement(path).verified
    with pytest.raises(PasswordRequired, match="wrong password"):
        parse_statement(path, "wrong")  # but not if you name one yourself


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


def _statement(path, rows, closing=""):
    lines = ["Account No.,XXXXXX5555", "Opening Balance,1000.00", "", "Date,Description,Debit,Credit,Balance", *rows, closing]
    path.write_text("\n".join(lines), encoding="utf-8")
    return parse_statement(path)


def test_a_row_without_a_balance_is_checked_with_the_next_one(tmp_path):
    good = ["01-05-2025,UPI/A/1/UPI,100.00,,900.00", "02-05-2025,UPI/B/2/UPI,50.00,,", "03-05-2025,UPI/C/3/UPI,,25.00,875.00"]
    assert _statement(tmp_path / "good.csv", good).verified
    bad = [good[0], "02-05-2025,UPI/B/2/UPI,,50.00,", good[2]]  # the payment read as income
    stmt = _statement(tmp_path / "bad.csv", bad)
    assert not stmt.verified and stmt.chain_breaks == [2]


def test_a_last_row_without_a_balance_needs_the_closing_balance(tmp_path):
    rows = ["01-05-2025,UPI/A/1/UPI,100.00,,900.00", "02-05-2025,UPI/B/2/UPI,50.00,,"]
    stmt = _statement(tmp_path / "a.csv", rows)
    assert not stmt.verified and stmt.chain_breaks == [1]
    assert stmt.warnings == ["The last row has no balance, so it can't be checked."]
    assert _statement(tmp_path / "b.csv", rows, "Closing Balance,,,,850.00").verified
    assert not _statement(tmp_path / "c.csv", rows, "Closing Balance,,,,849.00").verified


def test_balances_that_cannot_be_read_are_not_a_missing_column(tmp_path):
    rows = ["01-05-2025,UPI/A/1/UPI,100.00,,n/a", "02-05-2025,UPI/B/2/UPI,50.00,,n/a"]
    stmt = _statement(tmp_path / "a.csv", rows)
    assert stmt.has_balance and not stmt.verified and stmt.chain_breaks


@pytest.mark.parametrize("summary", [
    ["Statement Summary,,,,", "Opening Balance,Dr Count,Debits,Credits,Closing Bal", "1000.00,1,100.00,0.00,{closing}"],
    ["Account Statement Summary,,,,", "Opening Balance,1000.00,,,", "Closing Balance,{closing},,,"],
])
def test_totals_under_the_table(tmp_path, summary):
    """The first total could also be read as an Excel date with an amount, so nothing after the title is a row."""
    row = "01-05-2025,UPI/A/1/UPI,100.00,,900.00"
    stmt = _statement(tmp_path / "a.csv", [row, *(line.format(closing="900.00") for line in summary)])
    assert stmt.verified and len(stmt.txns) == 1
    assert (stmt.opening_balance, stmt.closing_balance) == (1000_00, 900_00)
    stmt = _statement(tmp_path / "b.csv", [row, *(line.format(closing="800.00") for line in summary)])
    assert not stmt.verified  # a row is missing


def test_a_file_that_quotes_nothing(tmp_path):
    """A comma in a narration moves the amounts one column to the right, here in the last row too."""
    stmt = _statement(tmp_path / "a.csv", ["01-05-2025,NEFT DR-A-NETBANK, MUM-1,100.00,,900.00",
                                           "02-05-2025,UPI/B, C AND D/2/UPI,50.00,,850.00"])
    assert stmt.verified
    assert [(t.narration, t.amount) for t in stmt.txns] == [("NEFT DR-A-NETBANK, MUM-1", -100_00), ("UPI/B, C AND D/2/UPI", -50_00)]


@pytest.mark.parametrize("text, bank", [
    ("Branch: opposite Kotak Mahindra Bank, Pune\nRTGS/NEFT IFSC : HDFC0000001", "HDFC"),  # the code beats a name
    ("HDFC BANK Ltd. Page No .: 1\nOld account: Kotak Mahindra Bank", "HDFC"),  # else the first name
    ("Kotak Mahindra Bank\nIFSC Code: KKBK0000001", "KOTAK"),
    ("IFSC: ABCD0000001", None),
])
def test_which_bank(text, bank):
    assert find_bank(text) == bank
