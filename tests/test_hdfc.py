"""HDFC Bank: every layout reads exactly, and what its narrations mean. The statements are synthetic (see hdfc.py)."""

from datetime import date

import hdfc
import pandas as pd
import pytest

from fintrack.categorize import default_rules_frame
from fintrack.demo import DemoTxn, statement_transactions, write_csv
from fintrack.importer import run_import
from fintrack.ledger import load_imports, load_ledger
from fintrack.narration import parse_narration
from fintrack.parsing import parse_statement
from fintrack.reconcile import balance_gaps, missing_statements
from fintrack.util import write_csv_atomic

TRUTH = hdfc.transactions()


def figures(txns):
    return [(t.date, t.amount, t.balance) for t in txns]


@pytest.fixture(scope="module")
def files(tmp_path_factory):
    folder = tmp_path_factory.mktemp("hdfc")
    for name, write in hdfc.FORMATS.items():
        write(folder / name, TRUTH)
    return {name: folder / name for name in hdfc.FORMATS}


@pytest.mark.parametrize("name", hdfc.FORMATS)
def test_every_layout_reads_exactly(files, name):
    stmt = parse_statement(files[name])
    assert stmt.verified, (stmt.method, stmt.chain_breaks[:5], stmt.warnings)
    assert stmt.warnings == []
    assert figures(stmt.txns) == figures(TRUTH)
    assert [t.narration for t in stmt.txns] == [t.narration for t in TRUTH]  # with every space where it was
    assert [t.ref_no for t in stmt.txns] == [t.ref.lstrip("0") for t in TRUTH]
    assert (stmt.opening_balance, stmt.closing_balance) == (hdfc.OPENING, TRUTH[-1].balance)
    assert stmt.bank == "HDFC"
    if name == "hdfc.txt":  # only the table: neither an account number nor a period
        assert (stmt.account, stmt.account_known) == ("HDFC-MAIN", False)
    else:
        assert (stmt.account, stmt.account_known) == ("HDFC-4242", True)
        assert (stmt.period_start, stmt.period_end) == (hdfc.START, hdfc.END)


def test_the_pdf_has_narrations_that_go_on_on_the_next_page(files):
    """Otherwise the test above wouldn't cover them. Two pages begin with the same words, like a letterhead."""
    import pdfplumber

    rest = []  # what stands first on a page, below the letterhead, if it is in the narration column
    with pdfplumber.open(files["hdfc.pdf"]) as pdf:
        for page in pdf.pages[1:]:
            words = [w for w in page.extract_words() if w["top"] > 112]
            line = [w for w in words if w["top"] - min(x["top"] for x in words) < 2]
            if line[0]["x0"] > 60:
                rest.append(" ".join(w["text"] for w in line))
    assert rest.count("ND CURD") >= 2


@pytest.mark.parametrize("narration, channel, name", [
    ("NEFT CR-CITI0000002-ACME SOFTWARE PRIVATE LIMITED-ARJUN MEHTA-CITIN26244000001", "NEFT", "ACME SOFTWARE"),
    ("NEFT DR-SBIN0000999-RAMESH TRADERS-NETBANK, MUM-HDFCN26250000001-INVOICE 12", "NEFT", "RAMESH TRADERS"),
    ("UPI-SWIGGY-SWIGGY8@YBL-YESB0MCHUPI-624512345601-FOOD ORDER", "UPI", "SWIGGY"),
    ("UPI-BLINKIT-BLINKIT@HDFCBANK-HDFC0000001-626812345610-ORDER/88", "UPI", "BLINKIT"),  # "/" only in the remark
    ("UPI-XXXXXX1568-BARB0VJKANA-625912345609-NA", "UPI", "ACCOUNT XX1568"),
    ("REV-UPI-50100000004242-SWIGGY8@YBL-624512345601-FAILED", "UPI", "SWIGGY"),
    ("REV-UPI-50100000004242-9900000001@OKAXIS-625512345606-FAILED", "UPI", "REFUND"),
    ("IMPS-624812345604-ARJUN MEHTA-KKBK-XXXXXX4321-TO SAVINGS", "IMPS", "ARJUN MEHTA"),
    (".IMPS P2A CHARGES 624812345604 INCL GST", "CHARGES", "BANK CHARGES"),
    ("50100000009999-TPT-RENT SEPTEMBER-MEENA IYER", "TRANSFER", "MEENA IYER"),
    ("50100000009998-TPT-SHARE OF GIFTS-KAVITA RAO", "TRANSFER", "KAVITA RAO"),
    ("FT - CR - 50100000008888 - MEENA IYER", "TRANSFER", "MEENA IYER"),
    ("50100000008888- RD INSTALLMENT-SEP 2026", "OTHER", "RD INSTALLMENT"),
    ("ACH D- BSE LIMITED-P1234567", "NACH", "BSE"),
    ("ACH D- TP ACH IIL-1584396947", "NACH", "IIL"),
    ("POS 400000XXXXXX4242 DECATHLON SPORTS POS DEBIT", "CARD", "DECATHLON SPORTS"),
    ("CRV POS 400000XXXXXX4242 DECATHLON SPORTS", "CARD", "DECATHLON SPORTS"),
    ("ME DC SI 400000XXXXXX4242 NETFLIX", "CARD", "NETFLIX"),
    ("ATW-400000XXXXXX4242-S1ANBG01-BENGALURU", "ATM", "ATM CASH"),
    ("NWD-400000XXXXXX4242-0E123456-MYSURU", "ATM", "ATM CASH"),
    ("EAW-400000XXXXXX4242-T1BW0123-PUNE", "ATM", "ATM CASH"),
    ("FEE-ATM CASH(1TXN)05/09/26-MIR2624800001", "CHARGES", "BANK CHARGES"),
    ("CC 000400000XXXXXX1111 AUTOPAY SI-TAD", "BILLPAY", "CREDIT CARD 1111"),
    ("IB BILLPAY DR-HDFCWI-400000XXXXXX1111", "BILLPAY", "CREDIT CARD 1111"),
    ("INTEREST PAID TILL 30-SEP-2026", "INTEREST", "BANK INTEREST"),
])
def test_narrations(narration, channel, name):
    p = parse_narration(narration)
    assert (p.channel, p.counterparty) == (channel, name)


CATEGORIES = {
    "NEFT CR": "Uncategorized", "UPI-SWIGGY": "Food & Dining", "50100000009999-TPT": "Rent & Home", "POS": "Shopping",
    "ATW": "Cash Withdrawal", "IMPS-": "Self Transfer", "FEE-ATM": "Fees & Charges", "ACH D-": "Investments",
    "ME DC SI": "Subscriptions", "CC 0": "Credit Card Bill", "UPI-MANJU": "Groceries", "REV-UPI": "Food & Dining",
    "NWD": "Cash Withdrawal", "IB BILLPAY": "Credit Card Bill", "UPI-XXXXXX1568": "Uncategorized",
    ".IMPS P2A": "Fees & Charges", "50100000008888- RD": "Investments", "UPI-BLINKIT": "Groceries", "INTEREST": "Interest",
    "50100000009998-TPT": "Gifts & Donations",
}


def categories(cfg):
    led = load_ledger(cfg)
    return {start: set(led.loc[led["narration"].str.startswith(start), "category"]) for start in CATEGORIES}


def test_categories(project, files):
    run_import(project, [files["hdfc.xls"]])
    assert categories(project) == {start: {c} for start, c in CATEGORIES.items()}


def test_categories_with_the_rules_of_an_older_project(project, files):
    """rules.csv is made once and then belongs to the user, so what the bank itself prints has to work without it."""
    rules = default_rules_frame()
    write_csv_atomic(rules[~rules["category"].isin(["Cash Withdrawal", "Fees & Charges", "Interest"])], project.rules_csv)
    run_import(project, [files["hdfc.xls"]])
    assert categories(project) == {start: {c} for start, c in CATEGORIES.items()}


def test_your_own_rule_beats_the_texts_of_the_bank(project, files):
    rules = default_rules_frame()
    mine = rules.iloc[[0]].assign(pattern="FEE-ATM", category="Travel", direction="debit")
    write_csv_atomic(pd.concat([mine, rules]), project.rules_csv)
    run_import(project, [files["hdfc.xls"]])
    assert categories(project)["FEE-ATM"] == {"Travel"}


def test_the_same_account_in_every_layout(project, files):
    """Four files of the same two months, two with other names for the account: nothing is counted twice."""
    results, ledger = run_import(project, [files["hdfc.txt"], files["hdfc.pdf"], files["hdfc-mailed.pdf"], files["hdfc.xls"]])
    assert [(r.status, r.account) for r in results] == [("imported", "HDFC-4242")] * 4
    assert sum(r.added for r in results) == len(ledger) == len(TRUTH)
    assert [r.warnings for r in results if r.path.suffix == ".txt"] == [["Filed under HDFC ••4242, because the balances match."]]


def part(tmp_path, name, month):
    """One month as a file of its own."""
    txns = [t for t in TRUTH if t.date.month == month]
    path = tmp_path / f"{month}-{name}"
    hdfc.FORMATS[name](path, txns, date(2026, month, 1), max(t.date for t in txns))
    return path


@pytest.mark.parametrize("first, second, account", [
    (("hdfc.xls", 9), ("hdfc.txt", 10), "HDFC-4242"),  # the text file carries on from the known account
    (("hdfc.xls", 10), ("hdfc.txt", 9), "HDFC-4242"),  # or comes before it
    (("hdfc.txt", 9), ("hdfc.xls", 10), "HDFC-MAIN"),  # the account number turns up later
    (("hdfc.txt", 9), ("hdfc.txt", 10), "HDFC-MAIN"),
])
def test_a_file_without_an_account_number_finds_its_account(project, tmp_path, first, second, account):
    for name, month in (first, second):
        results, ledger = run_import(project, [part(tmp_path, name, month)])
        assert results[0].status == "imported"
    assert set(ledger["account"]) == {account}
    assert len(ledger) == len(TRUTH) and balance_gaps(ledger) == []


def test_another_account_stays_apart(project, tmp_path):
    """A second HDFC account and a Kotak account have nothing in common with the first one."""
    other = [DemoTxn(t.date, t.narration, t.amount, t.ref, t.balance + 7_000_00) for t in TRUTH if t.date.month == 9]
    hdfc.write_xls(tmp_path / "a.xls", TRUTH)
    hdfc.write_delimited(tmp_path / "b.txt", other)
    write_csv(tmp_path / "c.csv", statement_transactions(), date(2026, 9, 1), date(2026, 9, 30))
    results, ledger = run_import(project, [tmp_path / n for n in ("a.xls", "b.txt", "c.csv")])
    assert {r.path.name: r.account for r in results} == {"a.xls": "HDFC-4242", "b.txt": "HDFC-MAIN", "c.csv": "KOTAK-4321"}
    assert balance_gaps(ledger) == []


def test_default_account_of_another_bank_is_not_used(files):
    assert parse_statement(files["hdfc.txt"], default_account="KOTAK-1234").account == "HDFC-MAIN"
    assert parse_statement(files["hdfc.txt"], default_account="HDFC-7777").account == "HDFC-7777"
    assert parse_statement(files["hdfc.txt"], default_account="JOINT").account == "JOINT"  # a name of your own


@pytest.mark.parametrize("lost", [0, 100_00])
def test_quiet_days_between_two_text_files_are_no_missing_statement(project, tmp_path, lost):
    """They print no period, so a file seems to end with its last transaction. Only the balance shows if one is missing."""
    txns = [t for t in hdfc.transactions() if t.date.month == 9]
    first, second = [t for t in txns if t.date.day < 16], [t for t in txns if t.date.day > 17]
    balance = hdfc.OPENING
    for t in first + second:
        if t is second[0]:
            balance -= lost
        balance += t.amount
        t.balance = balance
    hdfc.FORMATS["hdfc.txt"](tmp_path / "a.txt", first)
    hdfc.FORMATS["hdfc.txt"](tmp_path / "b.txt", second)
    results, led = run_import(project, [tmp_path / "a.txt", tmp_path / "b.txt"])
    assert [r.status for r in results] == ["imported", "imported"]
    found = missing_statements(led, load_imports(project))
    assert found == ([("HDFC-MAIN", date(2026, 9, 16), date(2026, 9, 17))] if lost else [])
