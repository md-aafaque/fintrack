"""Credit cards: every layout reads exactly, what doesn't add up is refused, and paying the bill isn't spending twice.
The statements are synthetic (see cards.py)."""

from dataclasses import replace
from datetime import date

import cards
import hdfc
import pytest
from cards import MONTH, TRUTH, CardTxn, Month, write

from fintrack.parsing import RawTxn, parse_statement
from fintrack.parsing.cards import Cell, check, read_amount, read_labels

WITH_TOTALS = [name for name in cards.WRITERS if name != "icici.csv"]
# the month after: a purchase at the same pump, on the same day and for the same price as the last one in MONTH
NEXT = Month([CardTxn(date(2026, 10, 12), "INDIAN OIL PUNE", -2_000_00), CardTxn(date(2026, 10, 15), "NETBANKING TRANSFER", 1_500_00),
              CardTxn(date(2026, 11, 2), "SWIGGY BENGALURU", -333_00)], MONTH.closing, date(2026, 11, 12))


def rows(txns):
    return [(t.date, t.amount) for t in txns]


# --------------------------------------------------------------------------- reading

@pytest.mark.parametrize("name", cards.WRITERS)
def test_every_layout_reads_exactly(tmp_path, name):
    stmt = parse_statement(write(tmp_path / name))
    assert stmt.card and rows(stmt.txns) == rows(TRUTH)
    assert [t.narration for t in stmt.txns] == [t.text for t in TRUTH]
    assert (stmt.account, stmt.account_known) == (f"{name[:-4].removesuffix('-new').upper()}-CARD-{cards.LAST4}", True)
    assert (stmt.period_start, stmt.period_end) == (MONTH.start, MONTH.end)
    if name in WITH_TOTALS:
        assert stmt.verified and stmt.warnings == []
        assert (stmt.opening_balance, stmt.closing_balance) == (MONTH.opening, MONTH.closing)
    else:
        assert not stmt.verified and not stmt.mismatch
        assert len(stmt.warnings) == 1 and "No totals" in stmt.warnings[0]


def _changed(**amounts):
    """The rows as they are, except for some amounts (None: the row is missing)."""
    out = []
    for t in TRUTH:
        amount = amounts.get(t.text.split()[0].partition("*")[2] or t.text.split()[0], t.amount)
        out += [] if amount is None else [replace(t, amount=amount)]
    assert rows(out) != rows(TRUTH)
    return out


@pytest.mark.parametrize("name", WITH_TOTALS)
@pytest.mark.parametrize("damage", [
    {"BIGBASKET": -1_284_50},  # a misread digit
    {"CASHBACK": None},  # a missing row
    {"AUTOPAY": -8_250_75},  # a lost "Cr"
    {"BIGBASKET": -1_134_50, "NETBANKING": 1_400_00},  # two mistakes that cancel each other out
    {"BIGBASKET": -1_234_61},  # so small that rounding the total to whole rupees hides it
], ids=["digit", "row", "sign", "two", "paise"])
def test_a_statement_that_does_not_add_up_is_refused(tmp_path, name, damage):
    stmt = parse_statement(write(tmp_path / name, rows=_changed(**damage)))
    assert len(stmt.txns) >= len(TRUTH) - 1  # it was read, and as what it says
    assert not stmt.verified and "but it says ₹" in stmt.mismatch


@pytest.mark.parametrize("name", ["hdfc.pdf", "axis.pdf", "hdfc.csv"])
def test_a_payment_is_not_taken_for_the_sum_of_payments(tmp_path, name):
    """Its text is the same as the title in the summary. Then two mistakes that cancel each other out would go unnoticed."""
    month = Month([CardTxn(date(2026, 9, 15), "PAYMENT RECEIVED", 1_500_00), CardTxn(date(2026, 9, 16), "SWIGGY", -700_00)], -2_000_00)
    assert parse_statement(write(tmp_path / name, month)).verified
    wrong = [replace(month.txns[0], amount=1_400_00), replace(month.txns[1], amount=-600_00)]
    assert not parse_statement(write(tmp_path / name, month, wrong)).verified


@pytest.mark.parametrize("text, paise", [
    ("450.00", -450_00), ("1,23,450", -123450_00), ("450.00 Dr", -450_00), ("450.00 D", -450_00), ("C450.00", -450_00),
    ("` 450.00", -450_00), ("Rs. 450.00", -450_00), ("₹450.00", -450_00), ("450.00 Cr", 450_00), ("450.00CR", 450_00),
    ("450.00 C", 450_00), ("+ C 450.00", 450_00), ("+450.00", 450_00), ("-450.00", 450_00), ("(450.00)", 450_00),
    (450.0, -450_00), (-450.0, 450_00), ("20.00 USD", None), ("SWIGGY", None), ("", None),
])
def test_amounts(text, paise):
    assert read_amount(text) == paise


def test_only_a_total_in_whole_rupees_can_be_rounded():
    txns = [RawTxn(date(2026, 9, 14), "SWIGGY", -205_40, None)]
    labels = {"paid": [], "spent": [], "before": ["1,000.00"]}
    assert check(txns, labels | {"due": ["1,205.00"]}).ok
    assert check(txns, labels | {"due": ["1,205.30"]}).ok is False
    assert check(txns, labels | {"due": ["1,206.00"]}).ok is False
    assert check(txns, labels | {"due": []}).ok is None


def test_an_empty_place_in_the_summary():
    """The figure under another title isn't meant, and reward points aren't money."""
    line = lambda *cells: [Cell(text, x, x + 60) for x, text in cells]  # noqa: E731
    found = read_labels([line((0, "Opening Balance"), (100, "Payments"), (200, "Purchases"), (300, "Total Dues")),
                         line((10, "1,000.00"), (205, "200.00"), (310, "1,200.00")),
                         line((0, "Closing Balance"),), line((0, "1,234"),)])
    assert {k: v for k, v in found.items() if v} == {"before": ["1,000.00"], "spent": ["200.00"], "due": ["1,200.00"]}


def test_a_bank_statement_is_not_taken_for_a_card(tmp_path):
    """Neither one that names the card whose bill you paid nor one without a balance that names your debit card."""
    head = "Account No: 50100000004242\nCredit Card: 4000 00XX XXXX 1111\nTotal Amount Due,500.00\n"
    (tmp_path / "a.csv").write_text(head + "Date,Description,Debit,Credit,Balance\n01/09/2026,SWIGGY,100.00,,900.00\n"
                                           "02/09/2026,SALARY,,500.00,1400.00\n")
    (tmp_path / "b.csv").write_text("Account No: 50100000004242\nDebit Card No: 4000 00XX XXXX 9999\n"
                                    "Date,Description,Debit,Credit\n01/09/2026,SWIGGY,100.00,\n02/09/2026,SALARY,,500.00\n")
    a, b = parse_statement(tmp_path / "a.csv"), parse_statement(tmp_path / "b.csv")
    assert not a.card and a.verified and a.account == "KOTAK-4242"
    assert not b.card and b.account == "KOTAK-4242" and [t.amount for t in b.txns] == [-100_00, 500_00]


def test_totals_in_the_table_are_no_purchases(tmp_path):
    lines = ["Credit Card No: 4000 00XX XXXX 1111", "Date,Transaction Details,Amount", "13/09/2026,Previous Balance,1000.00",
             "14/09/2026,TOTAL ENERGIES PUNE,200.00", ",IGST,5.00", ",Total Purchases,205.00", "15/09/2026,PAYMENT RECEIVED,1000.00 CR",
             ",Closing Balance,205.00"]
    (tmp_path / "card.csv").write_text("\n".join(lines))
    stmt = parse_statement(tmp_path / "card.csv")
    assert [(t.date.day, t.narration, t.amount) for t in stmt.txns] == [
        (14, "TOTAL ENERGIES PUNE", -200_00), (14, "IGST", -5_00), (15, "PAYMENT RECEIVED", 1000_00)]
    assert stmt.verified


def test_the_period_is_not_that_of_an_offer(tmp_path):
    file = write(tmp_path / "hdfc.csv")
    file.write_bytes(file.read_bytes().replace(b"Account Summary", b"Offer valid from 01/10/2026 to 31/10/2027~|~\r\nAccount Summary")
                     .replace(b"1 EXAMPLE STREET", b"Sale from 01/08/2026 to 15/08/2026"))
    stmt = parse_statement(file)
    assert stmt.verified and (stmt.period_start, stmt.period_end) == (MONTH.start, MONTH.end)
