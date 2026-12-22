"""Credit cards: every layout reads exactly, what doesn't add up is refused, and paying the bill isn't spending twice.
The statements are synthetic (see cards.py)."""

from dataclasses import replace
from datetime import date

import cards
import hdfc
import pandas as pd
import pdfplumber
import pytest
from cards import MONTH, TRUTH, CardTxn, Month, write
from conftest import make_project

from fintrack import analytics as an
from fintrack import dashboard, explore
from fintrack.categorize import OVERRIDE_COLUMNS, Categorizer, default_rules_frame, load_categories
from fintrack.cli import main
from fintrack.importer import run_import
from fintrack.ledger import load_imports, load_ledger, statement_frame
from fintrack.narration import parse_card_narration
from fintrack.parsing import RawTxn, parse_statement
from fintrack.parsing.cards import Cell, check, read_amount, read_labels
from fintrack.reconcile import missing_statements, unchecked, what_was_checked
from fintrack.report import generate as generate_report
from fintrack.server import App
from fintrack.util import account_label, is_card, write_csv_atomic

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


# --------------------------------------------------------------------------- importing

def test_a_refused_statement_changes_nothing_unless_forced(project, tmp_path):
    file = write(tmp_path / "hdfc.csv", rows=_changed(BIGBASKET=-1_284_50))
    results, _ = run_import(project, [file])
    assert results[0].status == "unverified" and "NOT imported" in results[0].message
    assert load_ledger(project).empty and not load_imports(project).size
    results, _ = run_import(project, [file], force=True)
    assert results[0].status == "imported" and results[0].added == len(TRUTH)
    assert unchecked(load_imports(project)) == ["HDFC-CARD-1111"]


def test_any_other_card_with_the_account_option(project, tmp_path):
    """A file that doesn't show that it is a card's: then you have to say it."""
    file = tmp_path / "card.csv"
    file.write_text("Date,Description,Amount\n01/09/2026,SWIGGY,100.00\n02/09/2026,PAYMENT RECEIVED,500.00 CR\n")
    assert not parse_statement(file).card
    results, led = run_import(project, [file], account="kotak-card-9876")
    assert [(r.status, r.account) for r in results] == [("imported", "KOTAK-CARD-9876")]
    assert [(r.debit, r.credit, r.category) for r in led.itertuples()] == [
        (100, 0, "Food & Dining"), (0, 500, "Self Transfer")]


@pytest.mark.parametrize("first, second", [("hdfc.csv", "hdfc.pdf"), ("hdfc-new.pdf", "hdfc.xls"), ("icici.csv", "icici.pdf"),
                                           ("icici.pdf", "icici.csv")])
def test_the_same_month_in_two_formats_counts_once(project, tmp_path, first, second):
    results, _ = run_import(project, [write(tmp_path / first)])
    assert results[0].added == len(TRUTH)
    results, led = run_import(project, [write(tmp_path / second)])
    assert (results[0].added, results[0].duplicates) == (0, len(TRUTH))
    assert len(led) == len(TRUTH) and led["txn_id"].is_unique
    assert unchecked(load_imports(project)) == []  # the file with totals makes up for the one without


def test_a_month_that_was_downloaded_in_parts(project, tmp_path):
    """ICICI's file holds what you select, so two of them can overlap."""
    write(tmp_path / "a.csv", rows=TRUTH[:5], layout="icici.csv")
    write(tmp_path / "b.csv", rows=TRUTH[3:], layout="icici.csv")  # from the first of the two equal rows on
    results, led = run_import(project, [tmp_path / "a.csv", tmp_path / "b.csv"])
    assert [(r.added, r.duplicates) for r in results] == [(5, 0), (8, 2)]
    assert sorted(zip(led["date"], round((led["credit"] - led["debit"]) * 100))) == [(d.isoformat(), a) for d, a in sorted(rows(TRUTH))]


@pytest.mark.parametrize("together", [True, False])
def test_equal_purchases_in_two_months_are_two(project, tmp_path, together):
    files = [write(tmp_path / "oct.csv", layout="hdfc.csv"), write(tmp_path / "nov.csv", NEXT, layout="hdfc.csv")]
    if not together:
        run_import(project, files[:1])
    results, led = run_import(project, files)
    assert [(r.added, r.duplicates) for r in results][-1] == (3, 0)
    assert len(led[(led["date"] == "2026-10-12") & (led["debit"] == 2000)]) == 2
    results, led = run_import(project, [write(tmp_path / "nov.pdf", NEXT, layout="hdfc.pdf")])
    assert (results[0].added, results[0].duplicates, len(led)) == (0, 3, 16)


def test_missing_month_of_a_card(project, tmp_path):
    later = Month([CardTxn(date(2026, 12, 1), "SWIGGY BENGALURU", -100_00)], NEXT.closing, date(2026, 12, 12))
    run_import(project, [write(tmp_path / "oct.csv", layout="hdfc.csv"), write(tmp_path / "dec.csv", later, layout="hdfc.csv")])
    assert missing_statements(load_ledger(project), load_imports(project)) == [("HDFC-CARD-1111", date(2026, 10, 13), date(2026, 11, 12))]
    run_import(project, [write(tmp_path / "nov.csv", NEXT, layout="hdfc.csv")])
    assert missing_statements(load_ledger(project), load_imports(project)) == []


def test_nothing_is_missing_between_files_without_totals(project, tmp_path):
    """They hold what you selected, and say nothing about the days around it."""
    write(tmp_path / "a.csv", rows=TRUTH[:4], layout="icici.csv")
    write(tmp_path / "b.csv", rows=TRUTH[9:], layout="icici.csv")
    _, led = run_import(project, [tmp_path / "a.csv", tmp_path / "b.csv"])
    assert missing_statements(led, load_imports(project)) == []


# --------------------------------------------------------------------------- what the rows mean

@pytest.mark.parametrize("text, amount, channel, payee", [
    ("SWIGGY BENGALURU", -1, "CARD", "SWIGGY"),
    ("PYU*BIGBASKET BENGALURU", -1, "CARD", "BIGBASKET"),
    ("RAZ*Zepto Marketplace, Mumbai IN", -1, "CARD", "ZEPTO MARKETPLACE"),
    ("WWW SWIGGY IN BANGALORE", -1, "CARD", "SWIGGY"),
    ("OPENAI CHATGPT SUBSCR USD 20.00", -1, "CARD", "OPENAI CHATGPT SUBSCR"),
    ("AGODA COMPANY HOTEL BOOKING REF 5551234 MUMBAI", -1, "CARD", "AGODA COMPANY HOTEL BOOKING"),
    ("SWIGGY BENGALURU (Ref# 74332745200000000012345)", 1, "CARD", "SWIGGY"),
    ("UPI-NANDINI MILK PARLOUR-NANDINI.MILK@OKHDFCBANK-HDFC0000002-700000000001-MILK", -1, "UPI", "NANDINI MILK PARLOUR"),
    ("NETBANKING TRANSFER (Ref# 00000000000912345678901)", 1, "BILLPAY", "CARD PAYMENT"),
    ("AUTOPAY THANK YOU", 1, "BILLPAY", "CARD PAYMENT"),
    ("PAYMENT RECEIVED 000123456", 1, "BILLPAY", "CARD PAYMENT"),
    ("BBPS Payment received", 1, "BILLPAY", "CARD PAYMENT"),
    ("INFINITY PAYMENT RECEIVED, THANK YOU", 1, "BILLPAY", "CARD PAYMENT"),
    ("IGST DB @ 18.00%", -1, "CHARGES", "BANK CHARGES"),
    ("FCY MARKUP FEE", -1, "CHARGES", "BANK CHARGES"),
    ("LATE PAYMENT FEE", -1, "CHARGES", "BANK CHARGES"),
    ("FUEL SURCHARGE REVERSAL", 1, "CHARGES", "BANK CHARGES"),
    ("CARD WORLD GIFTS PUNE", -1, "CARD", "CARD WORLD GIFTS"),
    ("THANK YOU FOODS PUNE", -1, "CARD", "THANK YOU FOODS"),
])
def test_payees(text, amount, channel, payee):
    parsed = parse_card_narration(text, amount)
    assert (parsed.channel, parsed.counterparty) == (channel, payee)


def test_categories_on_a_card(project, tmp_path):
    """Your payment isn't income, and a rule of your own comes first."""
    own = pd.DataFrame([{"pattern": "FCY MARKUP", "category": "Travel", "direction": "debit"}])
    write_csv_atomic(pd.concat([own, default_rules_frame()], ignore_index=True).fillna(""), project.rules_csv)
    _, led = run_import(project, [write(tmp_path / "hdfc.csv")])
    assert dict(zip(led["narration"], led["category"])) == {
        "SWIGGY BENGALURU": "Food & Dining", "PYU*BIGBASKET BENGALURU": "Groceries", "NETBANKING TRANSFER": "Self Transfer",
        "CHAI POINT BENGALURU": "Food & Dining", "FCY MARKUP FEE": "Travel", "IGST DB @ 18.00%": "Fees & Charges",
        "AGODA COMPANY HOTEL BOOKING REF 5551234 MUMBAI": "Travel", "OPENAI CHATGPT SUBSCR USD 20.00": "Subscriptions",
        "CASHBACK CREDIT": "Cashback & Rewards", "AUTOPAY THANK YOU": "Self Transfer", "INDIAN OIL PUNE": "Fuel"}


@pytest.mark.parametrize("text, amount, category", [
    ("INTEREST REVERSAL", 80, "Fees & Charges"),  # on a bank account, this would be income
    ("HDFC BANK CREDIT CARD PAYMENT RECEIVED VIA CRED", 500, "Self Transfer"),
])
def test_general_patterns_come_after_what_a_card_means(project, tmp_path, text, amount, category):
    stmt = parse_statement(write(tmp_path / "hdfc.csv"))
    frame = statement_frame(replace(stmt, txns=[RawTxn(date(2026, 10, 1), text, amount * 100, None)]), "HDFC-CARD-1111", "", "", ["a"])
    engine = Categorizer.from_config(project)[0]
    assert engine.apply(frame)["category"].tolist() == [category]
    assert engine.apply(frame.assign(account="HDFC-4242"))["category"].tolist() != [category]


def enriched(cfg):
    return an.enrich(load_ledger(cfg), load_categories(cfg)[0], 4)


def test_the_bill_and_the_purchases_do_not_count_twice(project, tmp_path):
    hdfc.write_xls(tmp_path / "account.xls", hdfc.transactions())
    run_import(project, [tmp_path / "account.xls"])
    before = enriched(project)
    bills = before[before["counterparty"] == "CREDIT CARD 1111"]
    assert set(bills["category"]) == {"Credit Card Bill"}  # without the card's statement, the bill is the spending

    run_import(project, [write(tmp_path / "hdfc.csv")])
    after = enriched(project)
    bills = after[after["counterparty"] == "CREDIT CARD 1111"]
    assert dict(zip(bills["date"], bills["category"])) == {
        "2026-09-10": "Credit Card Bill", "2026-09-15": "Self Transfer", "2026-10-10": "Self Transfer",
        "2026-10-15": "Credit Card Bill"}  # the first and the last one aren't in the card's statement
    net_purchases = MONTH.spent - 200_00  # less the refund
    assert after["spend"].sum() - before["spend"].sum() == pytest.approx((net_purchases - MONTH.paid + 200_00 + 50_00) / 100)
    assert after["income"].sum() - before["income"].sum() == pytest.approx(50)  # the cashback


CARD_A, CARD_B, BANK = "HDFC-CARD-1111", "HDFC-CARD-2222", "KOTAK-4321"
TO_A, TO_B, CRED = "CC 000400000XXXXXX1111 AUTOPAY SI-TAD", "CC 000400000XXXXXX2222 AUTOPAY SI-TAD", "UPI/CRED CLUB/628012345678/payment"


@pytest.mark.parametrize("entries, transfers", [
    ([(BANK, 10, CRED, -500), (CARD_A, 11, "PAYMENT RECEIVED", 500)], [True]),
    ([(BANK, 10, CRED, -500), (CARD_A, 18, "PAYMENT RECEIVED", 500)], [False]),  # more than a week later
    ([(BANK, 10, CRED, -500), (CARD_A, 10, "PAYMENT RECEIVED", 499)], [False]),
    ([(BANK, 10, CRED, -500), (CARD_A, 10, "SWIGGY", 500)], [False]),  # a refund
    ([(BANK, 10, TO_B, -500), (CARD_A, 10, "PAYMENT RECEIVED", 500)], [False]),  # the bill of a card without statements
    ([(BANK, 10, TO_A, -500), ("HDFC-CARD-MAIN", 10, "PAYMENT RECEIVED", 500)], [True]),  # its number isn't known
    ([(BANK, 5, CRED, -500), (BANK, 10, CRED, -500), (CARD_A, 11, "PAYMENT RECEIVED", 500)], [False, True]),
    ([(BANK, 10, CRED, -500), (BANK, 11, TO_A, -500), (CARD_A, 10, "PAYMENT RECEIVED", 500)], [False, True]),
    ([(BANK, 10, CRED, -500), (BANK, 14, CRED, -500), (CARD_A, 10, "PAYMENT RECEIVED", 500), (CARD_A, 11, "PAYMENT RECEIVED", 500)],
     [True, True]),
    ([(BANK, 10, TO_A, -500), (BANK, 10, TO_B, -500), (CARD_B, 11, "PAYMENT RECEIVED", 500), (CARD_A, 12, "PAYMENT RECEIVED", 500)],
     [True, True]),
], ids=["match", "late", "amount", "refund", "other card", "unknown card", "nearest", "named first", "two payments", "two cards"])
def test_which_bills_match_a_payment(project, tmp_path, entries, transfers):
    stmt = parse_statement(write(tmp_path / "hdfc.csv"))
    frames = [statement_frame(replace(stmt, card=is_card(account), txns=[RawTxn(date(2026, 10, day), text, amount * 100, None)]),
                              account, "", "", [f"t{i}"]) for i, (account, day, text, amount) in enumerate(entries)]
    out = Categorizer.from_config(project)[0].apply(pd.concat(frames, ignore_index=True))
    got = out.loc[out["account"] == BANK, "category"].tolist()
    assert got == ["Self Transfer" if t else "Credit Card Bill" for t in transfers]


def test_your_correction_of_a_bill_stays(project, tmp_path):
    hdfc.write_xls(tmp_path / "account.xls", hdfc.transactions())
    _, led = run_import(project, [tmp_path / "account.xls", write(tmp_path / "hdfc.csv")])
    bill = led[(led["account"] == "HDFC-4242") & (led["date"] == "2026-10-10") & (led["debit"] == 8250.75)].iloc[0]
    assert bill["category"] == "Self Transfer"
    write_csv_atomic(pd.DataFrame([[bill["txn_id"], "Credit Card Bill", ""]], columns=OVERRIDE_COLUMNS), project.overrides_csv)
    led = Categorizer.from_config(project)[0].apply(led)
    assert led.set_index("txn_id").loc[bill["txn_id"], "category"] == "Credit Card Bill"


# --------------------------------------------------------------------------- the app, the reports, the command line

@pytest.fixture(scope="module")
def cfg(tmp_path_factory):
    """An account until the end of September and a card until 12 October."""
    root = tmp_path_factory.mktemp("card")
    cfg = make_project(root / "project")
    hdfc.write_xls(root / "account.xls", [t for t in hdfc.transactions() if t.date.month == 9], end=date(2026, 9, 30))
    results, _ = run_import(cfg, [root / "account.xls", write(root / "hdfc.csv")])
    assert [r.status for r in results] == ["imported", "imported"]
    return cfg


def test_account_names():
    assert [account_label(a) for a in (CARD_A, "SBI-CARD-MAIN", BANK)] == ["HDFC card ••1111", "SBI-CARD-MAIN", "Kotak ••4321"]


def test_the_default_month_is_the_last_one_of_the_bank(cfg):
    """October has only purchases on the card so far, and no balance."""
    assert App(cfg).meta({})["default_period"] == "2026-09"
    ahead = explore.upcoming(enriched(cfg))
    assert ahead["as_of"] == "2026-09-30"
    assert ahead["balance_now"] == enriched(cfg).query("account == 'HDFC-4242'")["balance"].iloc[-1]


def test_a_card_alone(project, tmp_path):
    run_import(project, [write(tmp_path / "hdfc.csv")])
    edf = enriched(project)
    assert App(project).meta({})["default_period"] == "2026-10"
    assert explore.upcoming(edf)["balance_now"] is None
    assert what_was_checked(edf) == "every card statement adds up to its own totals"
    data = dashboard.overview(project, edf, load_categories(project)[0], an.month_period(2026, 10), load_imports(project), date(2026, 11, 1))
    assert data["balance"] == [] and data["kpis"].get("closing_balance") is None


def test_health_in_the_app_and_in_the_report(cfg, tmp_path):
    edf, cats, imports = enriched(cfg), load_categories(cfg)[0], load_imports(cfg)
    args = an.month_period(2026, 9), imports, date(2026, 11, 1)
    health = dashboard.overview(cfg, edf, cats, *args)["health"]
    assert health["verified"].endswith("printed by the bank and every card statement adds up to its own totals")
    assert (health["unchecked"], health["missing"], health["gaps"]) == ([], [], [])
    with pdfplumber.open(generate_report(cfg, edf, cats, *args, out_dir=tmp_path)) as pdf:
        text = " ".join(" ".join(page.extract_text() for page in pdf.pages).split())
    assert "HDFC card ••1111: statements cover 13 Sep 2026 – 12 Oct 2026" in text
    assert "every card statement adds up to its own totals, so nothing is missing" in text


def test_health_with_a_file_that_has_nothing_to_check(project, tmp_path):
    run_import(project, [write(tmp_path / "icici.csv")])
    health = dashboard.overview(project, enriched(project), load_categories(project)[0], an.month_period(2026, 10),
                                load_imports(project), date(2026, 11, 1))["health"]
    assert (health["verified"], health["unchecked"]) == ("", ["ICICI card ••1111"])


def test_command_line(tmp_path, capsys):
    root = str(tmp_path / "cli")
    good, bad = write(tmp_path / "hdfc.csv"), write(tmp_path / "bad.csv", rows=_changed(CASHBACK=None), layout="hdfc.csv")
    assert main(["--project", root, "init"]) == 0
    assert main(["--project", root, "import", str(bad), "--no-llm"]) == 1
    out = " ".join(capsys.readouterr().out.split())
    assert "doesn't add up" in out and "With ₹9,751.37 due before, its payments and purchases lead to ₹14,428.89, but it says ₹14,379.00" in out
    assert main(["--project", root, "import", str(good), "--no-llm"]) == 0
    assert main(["--project", root, "check"]) == 0
    out = " ".join(capsys.readouterr().out.split())
    assert "totals verified" in out and "HDFC card ••1111" in out
    assert "All good: no duplicates, no missing periods, and every card statement adds up to its own totals." in out


def test_import_in_the_app(project, tmp_path):
    write(project.inbox_dir / "hdfc.xls")
    file = App(project).do_import({})["files"][0]
    assert (file["account"], file["verified"], file["checked_with"], file["added"]) == ("HDFC card ••1111", True, "totals", 13)
