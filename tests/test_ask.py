import json
import sqlite3
import threading
from datetime import date

import pandas as pd
import pytest

from fintrack import analytics as an
from fintrack.ask import Asker, QuerySpec, build_db, build_sql, display_frame, extract_sql, resolve_period, run_sql
from fintrack.categorize import load_categories
from fintrack.ledger import load_ledger

TODAY = date(2026, 11, 16)


@pytest.fixture(scope="module")
def cats(imported_project):
    return load_categories(imported_project)[0]


@pytest.fixture(scope="module")
def edf(imported_project, cats):
    return an.enrich(load_ledger(imported_project), cats)


class ScriptedLLM:
    """Stands in for Ollama: returns canned replies in order and records the prompts."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.messages = []

    def chat(self, messages, schema=None, temperature=0.0, max_tokens=None):
        self.messages.append(messages)
        reply = self.replies.pop(0)
        return json.dumps(reply) if isinstance(reply, dict) else reply


def spec(**kw):
    base = {"metric": "spend", "period": "all", "compare": "none", "group_by": "none", "categories": [],
            "payees": [], "top": 0}
    base.update(kw)
    return base


# --------------------------------------------------------------------------- database safety

def test_select_works(edf):
    df = run_sql(build_db(edf), "SELECT category, ROUND(SUM(spend)) AS spent FROM txns WHERE year = 2026 "
                                "GROUP BY category ORDER BY spent DESC")
    assert len(df) > 5 and df["spent"].iat[0] > 0


@pytest.mark.parametrize("sql", [
    "DELETE FROM txns", "INSERT INTO txns (id) VALUES ('x')", "DROP TABLE txns",
    "ATTACH DATABASE 'C:/temp/x.db' AS x", "PRAGMA table_info(txns)", "SELECT 1; DROP TABLE txns",
    "WITH x AS (SELECT 1) DELETE FROM txns",
])
def test_only_reads_are_allowed(edf, sql):
    conn = build_db(edf)
    with pytest.raises((sqlite3.Error, ValueError)):
        run_sql(conn, sql)
    assert run_sql(conn, "SELECT COUNT(*) AS n FROM txns")["n"].iat[0] == len(edf)


def test_runaway_query_is_stopped(edf):
    with pytest.raises(sqlite3.OperationalError):
        run_sql(build_db(edf), "SELECT COUNT(*) FROM txns a, txns b, txns c", timeout=0.5)


def test_database_can_be_queried_from_another_thread(edf):
    # the web server builds it once but answers every request on a new thread
    conn, out = build_db(edf), {}

    def work():
        try:
            out["n"] = int(run_sql(conn, "SELECT COUNT(*) AS n FROM txns")["n"].iat[0])
        except Exception as exc:  # noqa: BLE001 - reported by the assert below
            out["error"] = repr(exc)

    t = threading.Thread(target=work)
    t.start()
    t.join()
    assert out == {"n": len(edf)}


# --------------------------------------------------------------------------- structured answers

def test_simple_question_is_answered_from_the_data(edf, cats):
    llm = ScriptedLLM([spec(period="last-month", categories=["Food & Dining"])])
    ans = Asker(llm, edf, cats, TODAY).ask("How much did I spend on food last month?")
    expected = edf[(edf["month"] == "2026-10") & (edf["category"] == "Food & Dining")]["spend"].sum()
    assert ans.mode == "structured"
    assert ans.result.iat[0, 0] == pytest.approx(round(expected))
    assert ans.text == f"Spending on Food & Dining in Oct 2026: \u20b9{round(expected):,}."
    assert "Today is 2026-11-16" in llm.messages[0][0]["content"]


def test_year_on_year_is_trimmed_to_common_coverage(edf, cats):
    # demo data starts 1 Apr 2025, so "this year vs last year" must compare Apr-Oct with Apr-Oct
    llm = ScriptedLLM([spec(period="ytd", compare="same_period_last_year")])
    ans = Asker(llm, edf, cats, TODAY).ask("How is my spending this year compared to last year?")
    assert "from 1 Apr 2026 to 31 Oct 2026" in ans.text and "from 1 Apr 2025 to 31 Oct 2025" in ans.text
    this = edf[(edf["date"] >= "2026-04-01") & (edf["date"] <= "2026-10-31")]["spend"].sum()
    assert ans.result.iat[0, 0] == pytest.approx(round(this))


def test_payee_comparison_only_counts_those_payees(edf, cats):
    llm = ScriptedLLM([spec(period="this-year", group_by="payee", payees=["UBER", "RAPIDO"])])
    ans = Asker(llm, edf, cats, TODAY).ask("Did I spend more on Uber or Rapido this year?")
    assert set(ans.result["Payee"]) == {"Uber India", "Rapido"}
    assert ans.text.startswith("Paid to Uber, Rapido by payee")


def test_this_month_falls_back_to_latest_data(edf, cats):
    llm = ScriptedLLM([spec(period="this-month", categories=["Shopping"], compare="previous_period")])
    ans = Asker(llm, edf, cats, TODAY).ask("Did my shopping go up compared to last month?")
    assert ans.text.startswith("No statements for November 2026 yet, so this uses October 2026")
    assert "compared with" in ans.text


def test_follow_up_reuses_the_previous_question(edf, cats):
    llm = ScriptedLLM([spec(period="2025-11", payees=["AMAZON"]), spec(period="2025-12", payees=["AMAZON"])])
    asker = Asker(llm, edf, cats, TODAY)
    asker.ask("What did I spend at Amazon in November 2025?")
    asker.ask("and in December 2025?")
    roles = [m["content"] for m in llm.messages[1] if m["role"] == "user"]
    assert roles[-2] == "What did I spend at Amazon in November 2025?"


def test_spec_is_sanitised(cats):
    q = QuerySpec.from_json({"metric": "drop tables", "period": "2026", "compare": "maybe", "group_by": "colour",
                             "categories": ["Food & Dining", "Not real"], "payees": ["O'BRIEN; DROP", "x"],
                             "top": 10_000}, cats)
    assert (q.metric, q.compare, q.group_by, q.categories, q.top) == ("other", "none", "none", ["Food & Dining"], 100)
    assert q.payees == ["O'BRIEN DROP"]
    q.metric = "spend"
    sql = build_sql(q, date(2026, 1, 1), date(2026, 12, 31))
    assert "'%O''BRIEN DROP%'" in sql  # quotes are escaped, never closed early


@pytest.mark.parametrize("text, start, end", [
    ("last-3-months", date(2026, 8, 1), date(2026, 10, 31)),
    ("all", date(2025, 4, 1), date(2026, 10, 31)),
    ("gibberish", date(2025, 4, 1), date(2026, 10, 31)),
    ("FY2025-26", date(2025, 4, 1), date(2026, 3, 31)),
])
def test_resolve_period(text, start, end):
    p = resolve_period(text, TODAY, date(2025, 4, 1), date(2026, 10, 31))
    assert (p.start, p.end) == (start, end)


# --------------------------------------------------------------------------- free-form fallback

@pytest.mark.parametrize("reply", [
    "```sql\nSELECT 1 AS x\n```", "Here you go:\n```\nSELECT 1 AS x;\n```\nThis returns one.",
    "SELECT 1 AS x", "```sqlite\nselect 1 as x;\n```",
])
def test_extract_sql(reply):
    assert extract_sql(reply).lower() == "select 1 as x"


def test_fallback_retries_bad_sql_and_phrases_from_results(edf, cats):
    llm = ScriptedLLM([
        spec(metric="other"),
        "```sql\nSELECT nonsense FROM nowhere\n```",
        "```sql\nSELECT ROUND(AVG(debit)) AS avg_order FROM txns WHERE UPPER(narration) LIKE '%SWIGGY%'\n```",
        "Your average Swiggy order is \u20b9450.",
    ])
    ans = Asker(llm, edf, cats, TODAY).ask("What's my average Swiggy order size on rainy days?")
    assert ans.mode == "sql" and ans.attempts == 2
    assert "failed" in llm.messages[2][-1]["content"]  # the error was fed back to the model
    assert ans.text.startswith("Your average")


def test_display_frame_formats_money_not_counts():
    df = pd.DataFrame({"category": ["Rent"], "spent": [22000.0], "payments": [12], "this_year": [264000.0],
                       "year": [2026], "savings_rate_pct": [23.45], "change_pct": [-12.3]})
    out = display_frame(df)
    assert out["spent"].iat[0] == "\u20b922,000"
    assert out["this_year"].iat[0] == "\u20b92,64,000"
    assert out["payments"].iat[0] == 12 and out["year"].iat[0] == 2026
    assert out["savings_rate_pct"].iat[0] == "23.4%" or out["savings_rate_pct"].iat[0] == "23.5%"
    assert out["change_pct"].iat[0] == "-12%"
