from datetime import date

import pytest

from fintrack import analytics as an
from fintrack.categorize import load_categories
from fintrack.ledger import load_ledger

TODAY = date(2026, 11, 16)


@pytest.mark.parametrize("spec, start, end, kind", [
    ("2026-10", date(2026, 10, 1), date(2026, 10, 31), "month"),
    ("oct-2026", date(2026, 10, 1), date(2026, 10, 31), "month"),
    ("2026-Q3", date(2026, 7, 1), date(2026, 9, 30), "quarter"),
    ("Q1-2026", date(2026, 1, 1), date(2026, 3, 31), "quarter"),
    ("2025", date(2025, 1, 1), date(2025, 12, 31), "year"),
    ("FY2025-26", date(2025, 4, 1), date(2026, 3, 31), "fy"),
    ("FY26", date(2025, 4, 1), date(2026, 3, 31), "fy"),
    ("last-month", date(2026, 10, 1), date(2026, 10, 31), "month"),
    ("last-quarter", date(2026, 7, 1), date(2026, 9, 30), "quarter"),
    ("fytd", date(2026, 4, 1), date(2027, 3, 31), "fy"),
    ("2026-01-05..2026-02-10", date(2026, 1, 5), date(2026, 2, 10), "custom"),
    ("2026-01/2026-03", date(2026, 1, 1), date(2026, 3, 31), "custom"),
    ("oct-2025 to FY2025-26", date(2025, 10, 1), date(2026, 3, 31), "custom"),
    ("2026-10-05", date(2026, 10, 5), date(2026, 10, 5), "custom"),
    ("yesterday", date(2026, 11, 15), date(2026, 11, 15), "custom"),
    ("last-week", date(2026, 11, 9), date(2026, 11, 15), "custom"),  # Monday to Sunday; today is a Monday
    ("last-7-days", date(2026, 11, 10), date(2026, 11, 16), "custom"),
    ("last 2 weeks", date(2026, 11, 3), date(2026, 11, 16), "custom"),
    ("FY2026-27-Q1", date(2026, 4, 1), date(2026, 6, 30), "quarter"),
    ("Q4 of FY2025-26", date(2026, 1, 1), date(2026, 3, 31), "quarter"),
])
def test_parse_period(spec, start, end, kind):
    p = an.parse_period(spec, TODAY)
    assert (p.start, p.end, p.kind) == (start, end, kind)


def test_period_navigation():
    p = an.parse_period("2026-03", TODAY)
    assert (p.prev().start, p.prev().end) == (date(2026, 2, 1), date(2026, 2, 28))
    assert p.last_year().start == date(2025, 3, 1)
    assert an.parse_period("2026-Q1", TODAY).prev().start == date(2025, 10, 1)
    assert an.parse_period("FY2025-26", TODAY).prev().label == "FY 2024-25"
    for unknown in ("someday", "2026-13", "2026-03..2026-01", "2026-09,2026-10"):
        with pytest.raises(ValueError):
            an.parse_period(unknown, TODAY)


@pytest.fixture(scope="module")
def edf(imported_project):
    cats, _ = load_categories(imported_project)
    return an.enrich(load_ledger(imported_project), cats)


def test_kinds_and_refunds(edf):
    salary = edf[edf["category"] == "Salary"]
    assert (salary["kind"] == "income").all() and (salary["income"] > 0).all()
    people = edf[edf["category"] == "People"]
    assert set(people.loc[people["amount"] > 0, "kind"]) == {"income"}
    assert set(people.loc[people["amount"] < 0, "kind"]) == {"expense"}
    refund = edf[(edf["category"] == "Shopping") & (edf["amount"] > 0)]
    assert len(refund) == 1 and refund["spend"].iat[0] < 0  # a refund reduces shopping spend
    assert (edf.loc[edf["category"] == "Self Transfer", ["spend", "income"]] == 0).all().all()


def test_like_for_like_partial_period(edf):
    p = an.parse_period("2026-10", TODAY)
    cmp = an.compare(edf, p, date(2025, 4, 1), date(2026, 10, 15))
    assert cmp.partial and (cmp.start, cmp.end) == (date(2026, 10, 1), date(2026, 10, 15))
    assert (cmp.prev.start, cmp.prev.end) == (date(2026, 9, 1), date(2026, 9, 15))
    assert (cmp.ly.start, cmp.ly.end) == (date(2025, 10, 1), date(2025, 10, 15))


@pytest.mark.parametrize("spec", ["2026-09", "2026-02", "2026-Q1"])
def test_finished_period_is_compared_with_the_whole_earlier_one(edf, spec):
    # September has 30 days and August 31: the 31st used to be left out of "August"
    p = an.parse_period(spec, TODAY)
    cmp = an.compare(edf, p, date(2025, 4, 1), date(2026, 10, 31))
    before = p.prev()
    assert (cmp.prev.start, cmp.prev.end) == (before.start, before.end) and cmp.prev_label == before.short


def test_totals_are_consistent(edf):
    s = an.summarize(edf, date(2025, 4, 1), date(2026, 3, 31))
    assert s.money_in - s.money_out == pytest.approx(
        (edf[(edf["date"] <= "2026-03-31")]["amount"]).sum(), abs=0.01)
    assert s.by_category.sum() == pytest.approx(s.spend, abs=0.01)
    assert s.income_by_category.sum() == pytest.approx(s.income, abs=0.01)


def test_recurring_detection(edf):
    rec = an.recurring(edf, date(2026, 10, 31)).set_index("key")
    for key in ("NETFLIXCOM", "RAMESHKUMAR", "SPOTIFYINDIA", "ICCLMFSIP"):
        assert rec.loc[key, "cadence"] == "monthly" and rec.loc[key, "active"]
    assert rec.loc["GOOGLEYOUTUBE", "is_new"]
    assert not rec.loc["DISNEYHOTSTAR", "active"]  # stopped after Apr 2026
    assert rec.loc["DISNEYHOTSTAR", "cadence"] == "quarterly"


def test_insights_mention_the_food_spike(edf):
    p = an.parse_period("2026-10", TODAY)
    cmp = an.compare(edf, p, date(2025, 4, 1), date(2026, 10, 31))
    rec = an.recurring(edf, cmp.end)
    notes = an.insights(cmp, edf, rec, an.budget_table(cmp.cur, {}))
    assert any("Food & Dining jumped" in n for n in notes)
    assert any("YouTube" in n or "Youtube" in n for n in notes)


def test_budget_prorating():
    assert an.months_equivalent(date(2026, 1, 1), date(2026, 3, 31)) == pytest.approx(3.0)
    assert an.months_equivalent(date(2026, 2, 1), date(2026, 2, 14)) == pytest.approx(0.5)
