"""Two accounts side by side: a Kotak one (the demo data) and an HDFC one whose statements begin on 1 Sep 2026."""

from datetime import date, timedelta

import hdfc
import pdfplumber
import pytest
from conftest import make_project

from fintrack import analytics as an
from fintrack import dashboard, explore
from fintrack.categorize import load_categories
from fintrack.cli import main
from fintrack.config import load_config
from fintrack.demo import generate
from fintrack.importer import run_import
from fintrack.ledger import load_imports, load_ledger
from fintrack.report import generate as generate_report
from fintrack.server import App
from fintrack.util import account_label, fmt_inr

KOTAK, HDFC = generate(), hdfc.transactions()


def held(day: date) -> float:
    """What both accounts hold at the end of a day, from the statements' own data."""
    total = 0
    for txns in (KOTAK, HDFC):
        until = [t.balance for t in txns if t.date <= day]
        total += until[-1] if until else 0  # an account counts from its first statement on
    return total / 100


@pytest.fixture(scope="module")
def cfg(tmp_path_factory, demo_files):
    root = tmp_path_factory.mktemp("two")
    cfg = make_project(root / "project")
    hdfc.write_xls(root / "hdfc.xls", HDFC)
    results, _ = run_import(cfg, [*demo_files.values(), root / "hdfc.xls"])
    assert {r.account for r in results} == {"KOTAK-4321", "HDFC-4242"}
    return cfg


@pytest.fixture(scope="module")
def edf(cfg):
    return an.enrich(load_ledger(cfg), load_categories(cfg)[0], 4)


@pytest.mark.parametrize("account, label", [
    ("KOTAK-4321", "Kotak ••4321"), ("HDFC-4242", "HDFC ••4242"), ("SBI-0001", "SBI ••0001"), ("HDFC-MAIN", "HDFC-MAIN"),
])
def test_account_label(account, label):
    assert account_label(account) == label


def test_day_view_adds_up_over_both_accounts(edf):
    view = explore.day_view(edf, date(2026, 10, 25), around=7)
    assert len(view["days"]) == 15
    for d in view["days"]:
        day = date.fromisoformat(d["date"])
        if d["count"]:
            assert (d["opening"], d["closing"]) == pytest.approx((held(day - timedelta(days=1)), held(day)))
            assert d["opening"] + d["money_in"] - d["money_out"] == pytest.approx(d["closing"])
    last = explore.day_view(edf, date(2026, 10, 31))["days"][0]
    assert {r["account"] for r in last["rows"]} == {"KOTAK-4321"}  # nothing happened in the other one, but it counts
    assert last["closing"] == pytest.approx(held(date(2026, 10, 31)))


def test_the_day_an_account_begins(edf):
    first = explore.day_view(edf, date(2026, 9, 1))["days"][0]
    assert first["opening"] == pytest.approx(held(date(2026, 8, 31)) + hdfc.OPENING / 100)
    assert first["opening"] + first["money_in"] - first["money_out"] == pytest.approx(first["closing"])


def test_balance_chart_counts_an_account_on_days_without_a_transaction(edf):
    only_kotak_moves = edf[(edf["account"] == "KOTAK-4321") | (edf["date"] < "2026-10-05") | (edf["date"] > "2026-10-20")]
    for data in (edf, only_kotak_moves[only_kotak_moves["date"] != "2026-10-01"]):
        chart = an.balance_series(data, date(2026, 10, 2), date(2026, 10, 31))
        assert chart["balance"].iat[-1] == pytest.approx(held(date(2026, 10, 31)))
        jumps = chart["balance"].diff().abs().max()
        assert jumps < 60_000  # an account that appears or disappears would move it by its whole balance
    before = an.balance_series(edf, date(2026, 8, 1), date(2026, 8, 31))
    assert before["balance"].iat[-1] == pytest.approx(held(date(2026, 8, 31)))


def test_an_account_without_a_transaction_in_the_period_still_counts(edf):
    quiet = edf[(edf["account"] == "KOTAK-4321") | (edf["date"] <= "2026-09-30")]
    october = date(2026, 10, 1), date(2026, 10, 31)
    hdfc_then = [t.balance for t in HDFC if t.date <= date(2026, 9, 30)][-1] / 100
    kotak_now = KOTAK[-1].balance / 100
    assert an.balance_series(quiet, *october)["balance"].iat[-1] == pytest.approx(kotak_now + hdfc_then)
    assert an.account_balances(quiet, *october)["closing"].to_dict() == pytest.approx({"KOTAK-4321": kotak_now, "HDFC-4242": hdfc_then})


def overview_of_october(cfg, edf):
    return dashboard.overview(cfg, edf, load_categories(cfg)[0], an.month_period(2026, 10), load_imports(cfg), date(2026, 11, 2))


def test_overview(cfg, edf):
    d = overview_of_october(cfg, edf)
    assert d["accounts"] == ["HDFC ••4242", "Kotak ••4321"]
    assert d["kpis"]["opening_balance"] == pytest.approx(held(date(2026, 9, 30)))
    assert d["kpis"]["closing_balance"] == pytest.approx(held(date(2026, 10, 31)))


def test_pdf_report(cfg, edf):
    out = generate_report(cfg, edf, load_categories(cfg)[0], an.month_period(2026, 10), load_imports(cfg), date(2026, 11, 2))
    with pdfplumber.open(out) as pdf:
        text = " ".join(" ".join(p.extract_text() for p in pdf.pages).split())
    assert "HDFC ••4242, Kotak ••4321" in text
    opening, closing = (fmt_inr(held(d), decimals=0) for d in (date(2026, 9, 30), date(2026, 10, 31)))
    assert f"Account balance: {opening} → {closing}." in text


def test_txns_on_the_command_line(cfg, capsys):
    assert main(["--project", str(cfg.root), "txns", "--period", "2026-10", "--limit", "200"]) == 0
    out = capsys.readouterr().out
    assert "HDFC ••4242" in out and "Kotak ••4321" in out


def test_a_missing_statement_says_which_account(tmp_path, demo_files, capsys):
    cfg = make_project(tmp_path / "project")
    hdfc.write_xls(tmp_path / "hdfc.xls", HDFC)
    run_import(cfg, [*(p for name, p in demo_files.items() if name != "2026 Jul-Sep.pdf"), tmp_path / "hdfc.xls"])
    edf = an.enrich(load_ledger(cfg), load_categories(cfg)[0], 4)
    d = overview_of_october(cfg, edf)
    assert [(m["account"], m["start"], m["end"]) for m in d["health"]["missing"]] == [("Kotak ••4321", "2026-07-01", "2026-09-30")]
    assert [g["account"] for g in d["health"]["gaps"]] == ["Kotak ••4321"]
    main(["--project", str(cfg.root), "check"])
    assert "Missing statement for Kotak ••4321" in " ".join(capsys.readouterr().out.split())


def test_filter_by_account(cfg):
    app = App(load_config(cfg.root))
    assert app.meta({})["accounts"] == [{"key": "HDFC-4242", "name": "HDFC ••4242"}, {"key": "KOTAK-4321", "name": "Kotak ••4321"}]
    everything, one = app.transactions({}), app.transactions({"account": "HDFC-4242"})
    assert (everything["total"], one["total"]) == (len(KOTAK) + len(HDFC), len(HDFC))
    assert {r["account"] for r in one["rows"]} == {"HDFC-4242"} and one["monthly"]  # a filter, so it has a summary
    assert app.transactions({"account": "HDFC-4242", "q": "swiggy", "dir": "in"})["total"] == 2
