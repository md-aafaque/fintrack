import json
import random
import sqlite3
import threading
from datetime import date

import pandas as pd
import pytest

from fintrack import analytics as an
from fintrack.ask import (_EXAMPLES, COMPARE, GROUPS, METRICS, PERIOD_WORDS, Asker, QuerySpec, build_db, build_sql,
                          display_frame, extract_sql, in_words, left_out, read_payments, resolve_period, run_sql,
                          run_structured, with_named_categories, without_invented_period)
from fintrack.categorize import load_categories
from fintrack.ledger import load_ledger
from fintrack.util import fmt_inr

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
    base = {"metric": "spend", "also": "none", "period": "all", "compare": "none", "group_by": "none", "categories": [],
            "payees": [], "top": 0}
    base.update(kw)
    return base


def answer(edf, cats, question, **form):
    """What fin ask says when the model fills in this form."""
    return Asker(ScriptedLLM([spec(**form)]), edf, cats, TODAY).ask(question)


def spent(edf, start, end, column="spend", **where):
    rows = edf[(edf["date"] >= start) & (edf["date"] <= end)]
    for name, value in where.items():
        rows = rows[rows[name] == value]
    return round(rows[column].sum())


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


@pytest.mark.parametrize("follow_up, period, same", [
    ("and in September?", "2026-09", True), ("what about FY2025-26?", "FY2025-26", True),
    ("Same for Q2 2026", "2026-Q2", True), ("and in total?", "all", False),
    ("and on Uber in September?", "2026-09", False),
])
def test_follow_up_that_only_names_a_time_changes_only_the_time(edf, cats, follow_up, period, same):
    # the second form is what the model gives for "and in September?": right month, groceries forgotten
    llm = ScriptedLLM([spec(period="2026-10", categories=["Groceries"]), spec(period=period)])
    asker = Asker(llm, edf, cats, TODAY)
    asker.ask("How much did I spend on groceries in October 2026?")
    now = asker.ask(follow_up).spec
    assert now.period == period and now.categories == (["Groceries"] if same else [])


def test_two_figures_in_one_question(edf, cats):
    ans = answer(edf, cats, "What were my income and spending this month?",
                 metric="income", also="spend", period="this-month")
    assert ans.result.to_dict("records") == [{"Income": spent(edf, "2026-10-01", "2026-10-31", "income"),
                                              "Spending": spent(edf, "2026-10-01", "2026-10-31")}]
    assert ans.text.count("No statements for November 2026 yet") == 1  # said once, not once per figure
    assert "Income in Oct 2026: " in ans.text and "Spending in Oct 2026: " in ans.text


def test_two_figures_by_month_share_a_table(edf, cats):
    ans = answer(edf, cats, "Uber per month in Q3 2026: how much, and how many rides?",
                 also="count", period="2026-Q3", group_by="month", payees=["UBER"])
    assert list(ans.result.columns) == ["Month", "Paid", "Transactions"] and len(ans.result) == 3


def test_two_figures_compared_say_which_is_which(edf, cats):
    ans = answer(edf, cats, "Savings rate and spending in October 2026 against September",
                 metric="savings_rate", also="spend", period="2026-10", compare="previous_period")
    shown = display_frame(ans.result)
    assert list(shown["Figure"]) == ["Savings rate", "Spending"]
    assert shown["Oct 2026"].iat[0].endswith("%") and shown["Oct 2026"].iat[1].startswith("\u20b9")


def test_two_named_periods_are_compared_whichever_comes_first(edf, cats):
    want = {"Dec 2025": spent(edf, "2025-12-01", "2025-12-31"), "May 2025": spent(edf, "2025-05-01", "2025-05-31")}
    for period in ("2025-05,2025-12", "2025-12, 2025-05"):
        ans = answer(edf, cats, "May 2025 or December 2025?", period=period, group_by="month")
        assert {k: ans.result[k].iat[0] for k in want} == want, period
        assert "in Dec 2025, compared with" in ans.text


def test_two_periods_in_a_row_are_compared_like_for_like(edf, cats):
    # the demo data starts in April 2025 and ends in October 2026, so only April to October is in both years
    ans = answer(edf, cats, "Did I spend more in 2025 or 2026?", period="2025,2026")
    assert "from 1 Apr 2026 to 31 Oct 2026, compared with" in ans.text and "from 1 Apr 2025 to 31 Oct 2025" in ans.text
    assert ans.spec.describe() == "Spending \u00b7 2025 vs 2026"


def test_finished_month_is_compared_with_every_day_of_the_one_before(edf, cats):
    ans = answer(edf, cats, "September against August?", period="2026-09", compare="previous_period")
    assert ans.result["Aug 2026"].iat[0] == spent(edf, "2026-08-01", "2026-08-31")


def test_top_months_are_the_highest_not_the_first(edf, cats):
    ans = answer(edf, cats, "Which 3 months had the highest spending?", group_by="month", top=3)
    by_month = edf.groupby("month")["spend"].sum().round().nlargest(3)
    assert list(ans.result["Spending"]) == list(by_month)
    assert ans.result["Month"].iat[0] == date.fromisoformat(by_month.index[0] + "-01").strftime("%b %Y")


def test_several_categories_are_listed_with_their_total(edf, cats):
    ans = answer(edf, cats, "How much did I spend on food and groceries in October 2026?",
                 period="2026-10", categories=["Food & Dining", "Groceries"])
    each = {c: spent(edf, "2026-10-01", "2026-10-31", category=c) for c in ("Food & Dining", "Groceries")}
    assert dict(ans.result.itertuples(index=False)) == each
    assert f"\u20b9{sum(each.values()):,} in total" in ans.text


def test_a_single_day(edf, cats):
    ans = answer(edf, cats, "What did I spend on 3 October 2026?", period="2026-10-03")
    assert ans.text.startswith("Spending on 3 Oct 2026: ")


def test_category_named_as_a_payee(cats):
    q = QuerySpec.from_json(spec(payees=["SUBSCRIPTION", "FOOD", "NETFLIX", "INCOME"]), cats)
    assert q.categories == ["Subscriptions", "Food & Dining"] and q.payees == ["NETFLIX", "INCOME"]


@pytest.mark.parametrize("question, period, kept", [
    ("What is my average Uber fare?", "this-month", False),
    ("Which 3 months had the highest spending?", "last-3-months", False),
    ("Which 3 months had the highest spending?", "this-year", False),
    ("How much did I spend over the past 3 months?", "last-3-months", True),
    ("How much did I spend on food last month?", "last-month", True),
    ("What did I spend in 2026?", "this-year", True),
    ("Total spending", "2026-10", True),  # only relative periods get made up
])
def test_made_up_periods_are_dropped(question, period, kept):
    assert without_invented_period(QuerySpec(period=period), question).period == (period if kept else "all")


@pytest.mark.parametrize("question, form, categories", [
    ("Top 3 subscriptions by total amount paid", {"group_by": "payee", "top": 3}, ["Subscriptions"]),
    ("How often do I pay for food or fuel?", {"metric": "count"}, ["Food & Dining", "Fuel"]),
    ("What did I spend at Netflix on subscriptions?", {"payees": ["NETFLIX"]}, []),  # the model had a reason
    ("How much of my salary did I spend?", {}, []),  # nothing is spent "on" a kind of income
    ("How much salary came in and how much did I spend?", {"metric": "income", "also": "spend"}, []),
])
def test_categories_named_in_the_question_are_not_dropped(cats, question, form, categories):
    assert with_named_categories(QuerySpec(**form), question, cats).categories == categories


def test_worked_examples_give_the_same_answer_both_ways(edf, cats):
    """The prompts teach by example, so the form and the SQL in each example must be right, and agree."""
    def amounts(table):
        return sorted(table.drop(columns="change_pct", errors="ignore").select_dtypes("number").to_numpy().ravel())

    asker = Asker(ScriptedLLM([]), edf, cats, TODAY)
    for question, form, sql in _EXAMPLES:
        question, form, sql = asker._fill(question), asker._fill(form), asker._fill(sql)
        q, by_sql = QuerySpec.from_json(form, cats), run_sql(asker.conn, sql)
        if q.metric == "other":
            assert not by_sql.empty, question
            continue
        assert not left_out(question, q, TODAY, asker.data_min, asker.data_max), question
        if "this month" in question or "this year's" in question:
            continue  # like-for-like dates and "latest data" are what the form adds
        by_form = run_structured(asker.conn, q, TODAY, asker.data_min, asker.data_max).table
        assert amounts(by_form) == pytest.approx(amounts(by_sql)), question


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
    ("last-7-days", date(2026, 10, 25), date(2026, 10, 31)),  # like months, counted back from the latest data
    ("last-week", date(2026, 11, 9), date(2026, 11, 15)),
    ("all", date(2025, 4, 1), date(2026, 10, 31)),
    ("FY2025-26", date(2025, 4, 1), date(2026, 3, 31)),
])
def test_resolve_period(text, start, end):
    p = resolve_period(text, TODAY, date(2025, 4, 1), date(2026, 10, 31))
    assert (p.start, p.end) == (start, end)


def test_unknown_period_is_an_error_not_all_the_data():
    with pytest.raises(ValueError):
        resolve_period("gibberish", TODAY, date(2025, 4, 1), date(2026, 10, 31))


# --------------------------------------------------------------------------- single payments and amount limits

@pytest.mark.parametrize("question, rest, limit, pick, n", [
    ("How many Zomato orders over ₹400 did I have?", "How many Zomato orders did I have?", (">", 400), "", 0),
    ("Total of payments worth more than Rs. 1.5 lakh", "Total of payments", (">", 150000), "", 0),
    ("What did orders of at least 2k come to?", "What did orders come to?", (">=", 2000), "", 0),
    ("How much did I spend on purchases above 12,34,567, in total?", "How much did I spend in total?",
     (">", 1234567), "", 0),
    ("How much did I spend on bills under 499.50?", "How much did I spend on bills?", ("<", 499.5), "", 0),
    ("What was my single largest payment in 2025?", "What was my single payment in 2025?", None, "largest", 1),
    ("Which 5 payments were the largest in October?", "Which payments in October?", None, "largest", 5),
    ("What was my most expensive purchase?", "What was my purchase?", None, "largest", 1),
    ("My cheapest Swiggy order", "My Swiggy order", None, "smallest", 1),
    ("When did I last pay rent?", "pay rent?", None, "last", 1),
    ("When was my last order from Zomato?", "order from Zomato?", None, "last", 1),
    ("How much was it the last time I paid Uber?", "How much was it I paid Uber?", None, "last", 1),
    ("Show my 3 most recent transactions", "Show my transactions", None, "last", 3),
    ("First payment to Netflix", "payment to Netflix", None, "first", 1),
    ("My largest orders over 1cr", "My orders", (">", 10000000), "largest", 10),
])
def test_code_reads_amount_limits_and_single_payments(question, rest, limit, pick, n):
    assert read_payments(question) == (rest, limit, pick, n)


@pytest.mark.parametrize("question", [
    "What were last month's payments to Uber?", "Last 3 months payments to Uber", "First quarter bills",
    "How many payments did I make last year?", "Did I spend more in the last week on orders?",
    "What are my biggest expenses?", "What is my biggest expense category?", "What was my least expensive order?",
    "How many Swiggy orders over 2 years?", "Total payments over 2025", "Orders over 5bn", "Orders over a lakh",
])
def test_code_leaves_other_questions_alone(question):
    assert read_payments(question) == (question, None, "", 0)


def test_orders_over_an_amount(edf, cats):
    llm = ScriptedLLM([spec(metric="count", period="2026-10", payees=["SWIGGY"]),
                       spec(metric="count", period="2026-09"), spec(payees=["ZOMATO"], group_by="month"),
                       spec(period="2026-10", payees=["SWIGGY"])])
    asker = Asker(llm, edf, cats, TODAY)
    swiggy = edf[edf["counterparty"].str.contains("SWIGGY") & (edf["debit"] > 500)]
    ans = asker.ask("How many Swiggy orders over 500 did I have in October 2026?")
    assert ans.text == ("Transactions with Swiggy (payments over ₹500) in Oct 2026: "
                        f"{(swiggy['month'] == '2026-10').sum()}.")
    assert ans.spec.describe() == "Transactions · 2026-10 · payees: SWIGGY · payments over ₹500"
    assert llm.messages[0][-1]["content"] == "How many Swiggy orders did I have in October 2026?"
    ans = asker.ask("and in September?")  # keeps the limit, and that it is about Swiggy
    assert ans.result["Transactions"].iat[0] == (swiggy["month"] == "2026-09").sum()
    ans = asker.ask("and from Zomato?")
    assert ans.text.startswith("Transactions with Zomato (payments over ₹500) in Sep 2026: ")
    ans = asker.ask("and how much did the Swiggy ones cost in October?")  # not just another name or time
    assert ans.result["Paid"].iat[0] == swiggy[swiggy["month"] == "2026-10"]["debit"].sum().round()


def test_nothing_found_is_zero_rather_than_blank(edf, cats):
    assert answer(edf, cats, "What did I pay Nobody?", payees=["NOBODY"]).text == (
        "Paid to Nobody across all your data: ₹0.")


def test_a_shortened_question_is_not_taken_for_a_follow_up(edf, cats):
    llm = ScriptedLLM([spec(period="2026-05", payees=["UBER"]), spec(categories=["Rent & Home"])])
    asker = Asker(llm, edf, cats, TODAY)
    asker.ask("How much did I pay Uber in May 2026?")
    asker.ask("When did I last pay rent?")  # the model only sees "pay rent?", which is as short as "and in June?"
    assert len(llm.messages[1]) == len(llm.messages[0])


def test_largest_and_last_payments(edf, cats):
    paid = edf[(edf["debit"] > 0) & (edf["kind"] != "transfer")]
    ans = answer(edf, cats, "Which 5 payments were the largest in October 2026?", period="2026-10", top=5)
    assert list(ans.result["Paid"]) == list(paid[paid["month"] == "2026-10"]["debit"].round().nlargest(5))
    assert ans.text.startswith("Largest 5 payments in Oct 2026: ₹") and ans.text.endswith("; and 2 more.")
    ans = answer(edf, cats, "What was my single largest payment in 2025?", metric="other", period="2025", top=5)
    assert list(ans.result["Paid"]) == [round(paid[paid["year"] == 2025]["debit"].max())]
    assert ans.text.startswith("Largest payment from 1 Apr 2025 to 31 Dec 2025: ₹")
    ans = answer(edf, cats, "When did I last pay rent?", metric="count", period="last-month", group_by="month")
    assert ans.text == "Last payment on Rent & Home across all your data: ₹22,000 to Ramesh Kumar on 3 Oct 2026."
    ans = answer(edf, cats, "What was my largest payment to a person in 2026?", period="2026")
    assert ans.text.startswith("Largest payment on People from 1 Jan 2026 to 31 Oct 2026: ₹10,000 to Sunita Mehta on ")
    ans = answer(edf, cats, "What was my last payment to Nobody?", payees=["NOBODY"])
    assert ans.text == "No payment to Nobody across all your data." and ans.result.empty


# --------------------------------------------------------------------------- does the form fit the question?

@pytest.mark.parametrize("question", [
    "Which months did I spend more than 90,000?", "What was my largest payment excluding rent?",
    "On which date did I spend the most?", "How much do I spend on weekends?", "What do I spend on Fridays?",
    "When did I start paying rent?", "How much do I spend per day?", "What did I spend each week in October?",
    "Which of my payments were above 20,000?", "What was my second largest payment?", "Orders over two thousand",
    "How many orders over 400 and under 900 did I have?", "What was my last transfer to my own account?",
    "How much did I spend in October excluding rent?", "How many different payees did I pay in October?",
])
def test_questions_the_form_has_no_field_for_go_straight_to_sql(edf, cats, question):
    llm = ScriptedLLM(["```sql\nSELECT COUNT(*) AS n FROM txns\n```"])  # no form is asked for
    assert Asker(llm, edf, cats, TODAY).ask(question, phrase=False).mode == "sql"


@pytest.mark.parametrize("question, form", [
    ("How much did I spend on food in October 2026?", {"period": "2026-10", "categories": ["Food & Dining"]}),
    ("Did I spend more in 2026 than 2025?", {"period": "2026", "compare": "previous_period"}),
    ("How much did I spend over the last 3 months?", {"period": "last-3-months"}),
    ("Which day of the week do I spend the most?", {"group_by": "weekday"}),
    ("How much were last month's payments to Uber?", {"period": "last-month", "payees": ["UBER"]}),
    ("What is my spending for the year to date?", {"period": "ytd"}),
    ("What percentage of my income did I save in 2026?", {"metric": "savings_rate", "period": "2026"}),
    ("By what percent did rent go up from Q2 to Q3 2026?", {"period": "2026-Q3", "compare": "previous_period"}),
    ("Which month had the lowest spending in 2026?", {"group_by": "month", "period": "2026"}),
    ("What did I spend in Q1 of FY2026-27?", {"period": "FY2026-27-Q1"}),
    ("What did I spend between 1 January and 15 March 2026?", {"period": "2026-01-01..2026-03-15"}),
    ("Top 5 payees in FY 25-26", {"group_by": "payee", "top": 5, "period": "FY2025-26"}),
    ("How much did I pay 7-Eleven?", {"payees": ["7-ELEVEN"]}),
])
def test_questions_the_form_answers_stay_with_the_form(edf, cats, question, form):
    assert answer(edf, cats, question, **form).mode == "structured"


@pytest.mark.parametrize("question, form", [
    ("What percentage of my 2026 spending went on food?", {"period": "2026", "categories": ["Food & Dining"]}),
    ("How many payments of 500 did I make in 2026?", {"metric": "count", "period": "2026"}),
    ("How did Q3 2026 compare with Q2?", {"period": "2026-Q4", "compare": "previous_period"}),
    ("How did Q3 2026 compare with Q2?", {"period": "2026-07,2026-06"}),  # months, not quarters
    ("Which 3 categories did I spend the least on?", {"group_by": "category", "top": 3}),
    ("What are my 5 biggest expenses?", {"top": 5}),  # without a grouping, "top" does nothing
    ("Where did I spend the most in 2026?", {"period": "2026"}),
    ("What was my largest payment in each month of 2026?", {"period": "2026"}),
    ("What was my largest payment by card?", {}),  # the form has no field for how it was paid
    ("What was my last salary payment?", {"categories": ["Salary"]}),
    ("What was my last self transfer payment?", {"categories": ["Self Transfer"]}),
    ("Was my largest order in May 2026 bigger than in June?", {"period": "2026-05,2026-06"}),
    ("What did I spend in the summer of 2026?", {"period": "2026-summer"}),
    ("What did I spend in January, May and June 2026?", {"period": "2026-01,2026-05,2026-06"}),  # no more than two
])
def test_a_form_that_leaves_something_out_is_not_used(edf, cats, question, form):
    llm = ScriptedLLM([spec(**form), "```sql\nSELECT COUNT(*) AS n FROM txns\n```"])
    assert Asker(llm, edf, cats, TODAY).ask(question, phrase=False).mode == "sql"


def test_any_form_the_model_can_fill_in_gets_an_answer(edf, cats):
    """The schema limits the shape of a form, not its sense: the same period twice, a savings rate without income..."""
    rnd = random.Random(7)
    periods = [*PERIOD_WORDS, "2026-10", "2025-05", "2026", "2030", "FY2026-27-Q1", "2026-Q2", "2026-10-03", "2026-13",
               "2026-03..2026-01", "last-99-months", "last-0-days", "0001", "9999", "next month", "", ","]

    class AnyForm:
        def chat(self, messages, schema=None, **_):
            if schema is None:
                return "```sql\nSELECT COUNT(*) AS n FROM txns\n```"
            return json.dumps(spec(
                metric=rnd.choice([*METRICS, "balance", "other"]), also=rnd.choice(["none", *METRICS]),
                period=",".join(rnd.choices(periods, k=rnd.choice([1, 1, 2, 3]))),
                compare=rnd.choice(["none", *COMPARE]), group_by=rnd.choice(["none", *GROUPS]),
                categories=rnd.sample(list(cats), rnd.choice([0, 0, 1, 2])),
                payees=rnd.sample(["UBER", "O'BRIEN", "%", "FOOD", "", "NOBODY"], rnd.choice([0, 0, 1, 2])),
                top=rnd.choice([0, 0, 1, 500, -2])))

    asker = Asker(AnyForm(), edf, cats, TODAY)
    questions = ["How much?", "What did I spend this year or last month?", "and in September?",
                 "What did orders over 400 come to?", "My last bills under 2k", "When did I first pay?"]
    for _ in range(600):
        ans = asker.ask(rnd.choice(questions), phrase=False)
        display_frame(ans.result)
        assert "nan" not in ans.text and "None" not in ans.text, ans


# --------------------------------------------------------------------------- free-form fallback

def test_follow_up_to_a_free_form_answer_keeps_its_query(edf, cats):
    first = "SELECT COUNT(*) AS n FROM txns\nWHERE counterparty LIKE '%ZOMATO%' AND weekday = 'Sun' AND year = 2026"
    llm = ScriptedLLM([f"```sql\n{first}\n```", f"```sql\n{first.replace('2026', '2025')}\n```",
                       spec(group_by="payee", top=5)])
    asker = Asker(llm, edf, cats, TODAY)
    asker.ask("How many weekend Zomato orders did I have in 2026?", phrase=False)
    assert asker.ask("and in 2025?", phrase=False).mode == "sql"  # the form has no field for weekends
    assert first in llm.messages[1][-2]["content"]
    assert asker.ask("Top 5 payees").mode == "structured"  # short, but not a follow-up
    assert "and in 2025?" not in [m["content"] for m in llm.messages[2]]


@pytest.mark.parametrize("reply", [
    "```sql\nSELECT 1 AS x\n```", "Here you go:\n```\nSELECT 1 AS x;\n```\nThis returns one.",
    "SELECT 1 AS x", "```sqlite\nselect 1 as x;\n```",
])
def test_extract_sql(reply):
    assert extract_sql(reply).lower() == "select 1 as x"


def test_fallback_retries_bad_sql(edf, cats):
    llm = ScriptedLLM([
        spec(metric="other"),
        "```sql\nSELECT nonsense FROM nowhere\n```",
        "```sql\nSELECT ROUND(AVG(debit)) AS avg_order FROM txns WHERE UPPER(narration) LIKE '%SWIGGY%'\n```",
    ])
    ans = Asker(llm, edf, cats, TODAY).ask("What's my average Swiggy order size on rainy days?")
    assert ans.mode == "sql" and ans.attempts == 2
    assert "failed" in llm.messages[2][-1]["content"]  # the error was fed back to the model
    assert ans.text == f"Avg order: {fmt_inr(ans.result.iat[0, 0])}."  # by code: the model isn't asked again


@pytest.mark.parametrize("columns, text", [
    ({"total_spent": [42505.0]}, "Total spent: \u20b942,505."),
    ({"date": ["2026-10-03"], "total_spent": [24451.0]}, "Date: 3 Oct 2026; total spent: \u20b924,451."),
    ({"days_without_spending": [3]}, "Days without spending: 3."),
    ({"SUM(debit)": [120.0]}, "Result: \u20b9120."),
    ({"day": ["2026-02-31"], "ref": ["a-b-c"]}, "Day: 2026-02-31; ref: a-b-c."),
    ({"payee": ["UBER INDIA", "RAPIDO"], "paid": [467.0, 90.0]}, "2 results:"),
])
def test_free_form_results_in_words(columns, text):
    assert in_words(pd.DataFrame(columns)) == text


def test_display_frame_formats_money_not_counts():
    df = pd.DataFrame({"category": ["Rent"], "spent": [22000.0], "payments": [12], "this_year": [264000.0],
                       "year": [2026], "savings_rate_pct": [23.45], "change_pct": [-12.3]})
    out = display_frame(df)
    assert out["spent"].iat[0] == "\u20b922,000"
    assert out["this_year"].iat[0] == "\u20b92,64,000"
    assert out["payments"].iat[0] == 12 and out["year"].iat[0] == 2026
    assert out["savings_rate_pct"].iat[0] == "23.4%" or out["savings_rate_pct"].iat[0] == "23.5%"
    assert out["change_pct"].iat[0] == "-12%"
