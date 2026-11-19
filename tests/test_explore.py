from datetime import date

import pandas as pd
import pytest

from fintrack import analytics as an
from fintrack import explore
from fintrack.categorize import load_categories
from fintrack.ledger import load_ledger


@pytest.fixture(scope="module")
def edf(imported_project):
    cats, _ = load_categories(imported_project)
    return an.enrich(load_ledger(imported_project), cats)


def test_parse_query():
    q = explore.parse_query("swiggy >500 <=2k #Goa cat:food 412345678901 ₹1499")
    assert q.text == ["swiggy"] and q.min == pytest.approx(500.005) and q.max == 2000
    assert q.tags == ["goa"] and q.cats == ["food"] and q.exact == [1499.0]
    assert q.numbers == [(412345678901.0, "412345678901")]


def test_filters(edf):
    rows = explore.filter_transactions(edf, q="swiggy >500")
    assert len(rows) and (rows["debit"] > 500).all() and rows["narration"].str.contains("SWIGGY").all()
    one = edf[edf["debit"] > 0].iloc[5]
    by_amount = explore.filter_transactions(edf, q=f"₹{one.debit:g}")
    assert one.txn_id in set(by_amount["txn_id"]) and ((by_amount["debit"] - one.debit).abs() < 0.01).all()
    ref = edf[edf["ref_no"].str.len() >= 12].iloc[0]
    assert explore.filter_transactions(edf, q=ref.ref_no)["txn_id"].tolist() == [ref.txn_id]  # bare number = reference
    oct_ = explore.filter_transactions(edf, start=date(2026, 10, 1), end=date(2026, 10, 31), direction="in")
    assert (oct_["credit"] > 0).all() and oct_["date"].str.startswith("2026-10").all()
    big = explore.filter_transactions(edf, sort="amount_desc").head(3)
    mag = big["debit"].where(big["debit"] > 0, big["credit"])
    assert mag.iat[0] == max(edf["debit"].max(), edf["credit"].max()) and mag.is_monotonic_decreasing


def test_summary_and_monthly(edf):
    rows = explore.filter_transactions(edf, q="netflix")
    s = explore.summarize(rows)
    assert s["count"] == len(rows) and s["avg_out"] == pytest.approx(649)
    months = explore.monthly_of(rows)
    assert len(months) == 19 and all(m["out"] == pytest.approx(649) for m in months)


def test_day_view_has_running_balance(edf):
    day = edf["date"].iloc[300]
    v = explore.day_view(edf, date.fromisoformat(day), around=1)
    assert len(v["days"]) == 3
    mid = v["days"][1]
    assert mid["date"] == day and mid["count"] == (edf["date"] == day).sum()
    assert mid["opening"] + mid["money_in"] - mid["money_out"] == pytest.approx(mid["closing"])
    assert v["prev_with_data"] < v["days"][0]["date"]


def test_calendar(edf):
    c = explore.calendar_days(edf, date(2026, 10, 1), date(2026, 10, 31))
    assert len(c["days"]) == 31 and c["scale"] > 0
    assert c["total_spend"] == pytest.approx(sum(d["spend"] for d in c["days"]), abs=1)
    assert [w["day"] for w in c["by_weekday"]] == ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def test_upcoming_predicts_salary_rent_and_balance(edf):
    up = explore.upcoming(edf, 31)
    names = {(i["name"], i["direction"]) for i in up["items"]}
    assert ("Acmetech Solutions", "in") in names and ("Ramesh Kumar", "out") in names
    assert up["items"][0]["date"] > up["as_of"]
    assert up["series"][0]["balance"] == up["balance_now"] and len(up["series"]) == 32


def test_alerts_find_planted_double_charge(edf):
    extra = edf.iloc[[100]].copy()
    extra["txn_id"] = "dup0000000000001"
    extra["day_seq"] = 99
    twice = pd.concat([edf, extra], ignore_index=True)
    d = date.fromisoformat(extra["date"].iat[0])
    found = explore.alerts(twice, d, d)
    dup = [a for a in found if a["type"] == "duplicate"]
    if extra["debit"].iat[0] >= 100:
        assert dup and "dup0000000000001" in dup[0]["ids"]
    assert not explore.alerts(twice, d, d, dismissed={a["id"] for a in found})


def test_people_and_profiles(edf):
    people = explore.people_balances(edf)
    ankit = next(p for p in people if p["name"] == "Ankit Verma")
    assert ankit["both_ways"] and ankit["net"] == pytest.approx(ankit["received"] - ankit["sent"])
    prof = explore.payee_profile(edf, "NETFLIXCOM")
    assert prof["median_out"] == pytest.approx(649) and prof["per_month"] == pytest.approx(1.0, abs=0.15)
    cat = explore.category_profile(edf, "Subscriptions", date(2026, 1, 1), date(2026, 12, 31))
    assert cat["payees"][0]["amount"] > 0 and cat["value_kind"] == "spend"


def test_search_all(edf):
    r = explore.search_all(edf, ["Food & Dining", "Fuel"], "swig")
    assert r["payees"][0]["name"].startswith("Swiggy") and r["transactions"]
    assert explore.search_all(edf, [], "14 oct")["day"] == "2026-10-14"
    assert explore.search_all(edf, ["Food & Dining"], "food")["categories"] == ["Food & Dining"]
