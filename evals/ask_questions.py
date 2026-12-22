"""The questions ``fin ask`` is scored on, and their answer key.

The right answers are worked out here from the raw synthetic transactions (``fintrack.demo.generate``) with
plain Python sums and the hand-written labels below. Nothing from fintrack's importer, categoriser, analytics or
ask modules is used, so a mistake in one of those costs points instead of being copied into the key.

The definitions are the README's: investments are savings, not spending; moves between your own accounts don't
count; a refund reduces the spending of its category; People counts money out as spending and money in as income.

``reference`` is one right way to get the answer: a filled-in form (dict) if the form can express the question,
otherwise SQL. The model never sees it. tests/test_ask_eval.py runs every reference and checks it against the key.

There are two sets of 40, five of each type. TUNING is for finding problems and trying fixes. HELD_OUT is the one
whose score gets published: it was written before any fix was made, and nothing was tuned on it.
"""

from __future__ import annotations

import calendar
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import date

from fintrack.demo import OWNER, generate

TODAY = date(2026, 11, 16)  # the data ends on 31 October 2026, so "last month" is October

# --------------------------------------------------------------------------- the raw data, labelled by hand

LABELS = [  # (text in the bank's description, payee, category); the first match wins
    ("ACMETECH SOLUTIONS", "ACMETECH", "Salary"),
    ("Int.Pd:", "INTEREST", "Interest"),
    ("INFOSYS LTD FINAL DIV", "INFOSYS", "Dividends"),
    ("INCOME TAX REFUND", "INCOME TAX", "Other Income"),
    ("ICCL MF SIP", "ICCL", "Investments"),
    ("SWEEP TRF", "SWEEP", "Self Transfer"),
    (OWNER, OWNER, "Self Transfer"),
    ("RAMESH KUMAR", "RAMESH KUMAR", "Rent & Home"),
    ("SUNITA MEHTA", "SUNITA MEHTA", "People"),
    ("ANKIT VERMA", "ANKIT VERMA", "People"),
    ("MANJUNATHA S", "MANJUNATHA", "People"),
    # a pet shop and a trader the built-in rules can't know: this is where the ledger puts them
    ("HEADS UP FOR TAILS", "HEADS UP FOR TAILS", "People"),
    ("SHREE BALAJI", "SHREE BALAJI", "Uncategorized"),
    ("CRED CLUB", "CRED", "Credit Card Bill"),
    ("ATRIA CONVERGENCE", "ATRIA", "Mobile & Internet"),
    ("BHARTI AIRTEL", "AIRTEL", "Mobile & Internet"),
    ("BESCOM", "BESCOM", "Bills & Utilities"),
    ("NETFLIX", "NETFLIX", "Subscriptions"),
    ("SPOTIFY", "SPOTIFY", "Subscriptions"),
    ("GOOGLE YOUTUBE", "YOUTUBE", "Subscriptions"),
    ("DISNEY HOTSTAR", "HOTSTAR", "Subscriptions"),
    ("SWIGGY INSTAMART", "INSTAMART", "Groceries"),
    ("BLINKIT", "BLINKIT", "Groceries"),
    ("ZEPTO", "ZEPTO", "Groceries"),
    ("AVENUE SUPERMARTS", "AVENUE SUPERMARTS", "Groceries"),
    ("SWIGGY", "SWIGGY", "Food & Dining"),
    ("ZOMATO", "ZOMATO", "Food & Dining"),
    ("EATCLUB", "EATCLUB", "Food & Dining"),
    ("THIRD WAVE COFFEE", "THIRD WAVE", "Food & Dining"),
    ("CHAI POINT", "CHAI POINT", "Food & Dining"),
    ("MEGHANA FOODS", "MEGHANA", "Food & Dining"),
    ("TRUFFLES CAFE", "TRUFFLES", "Food & Dining"),
    ("UBER", "UBER", "Transport"),
    ("RAPIDO", "RAPIDO", "Transport"),
    ("ROPPEN", "ROPPEN", "Transport"),
    ("BMRCL", "BMRCL", "Transport"),
    ("HPCL", "HPCL", "Fuel"),
    ("AMAZON", "AMAZON", "Shopping"),
    ("FLIPKART", "FLIPKART", "Shopping"),
    ("MYNTRA", "MYNTRA", "Shopping"),
    ("DECATHLON", "DECATHLON", "Shopping"),
    ("APOLLO PHARMACY", "APOLLO", "Health & Medical"),
    ("HDFC LIFE", "HDFC LIFE", "Insurance"),
    ("IRCTC", "IRCTC", "Travel"),
    ("INDIGO", "INDIGO", "Travel"),
    ("MAKEMYTRIP", "MAKEMYTRIP", "Travel"),
    ("ATW-", "ATM", "Cash Withdrawal"),
    ("SMS CHRG", "BANK CHARGES", "Fees & Charges"),
    ("CARD ANNUAL FEE", "BANK CHARGES", "Fees & Charges"),
]
_KINDS = {"Salary": "income", "Interest": "income", "Dividends": "income", "Other Income": "income",
          "Investments": "investment", "Self Transfer": "transfer"}  # the rest is spending; see Row.kind


@dataclass(frozen=True)
class Row:
    date: date
    payee: str
    category: str
    paise: int  # + money in, - money out
    balance: int  # paise in the account afterwards

    @property
    def kind(self) -> str:
        if self.category in ("People", "Uncategorized"):
            return "income" if self.paise > 0 else "expense"
        return _KINDS.get(self.category, "expense")


def _label(narration: str) -> tuple[str, str]:
    return next((payee, category) for text, payee, category in LABELS if text in narration)


ROWS = [Row(t.date, *_label(t.narration), t.amount, t.balance) for t in generate()]

Span = tuple[date, date]
EVER: Span = (ROWS[0].date, ROWS[-1].date)


def month(y: int, m: int) -> Span:
    return date(y, m, 1), date(y, m, calendar.monthrange(y, m)[1])


def year(y: int) -> Span:
    return date(y, 1, 1), date(y, 12, 31)


def rows(span: Span, category: str | None = None, payee: str | None = None) -> list[Row]:
    return [r for r in ROWS if span[0] <= r.date <= span[1] and category in (None, r.category) and payee in (None, r.payee)]


def spent(rs: list[Row]) -> float:
    return -sum(r.paise for r in rs if r.kind == "expense") / 100


def earned(rs: list[Row]) -> float:
    return sum(r.paise for r in rs if r.kind == "income") / 100


def invested(rs: list[Row]) -> float:
    return -sum(r.paise for r in rs if r.kind == "investment") / 100


def paid(rs: list[Row]) -> float:
    return -sum(r.paise for r in rs if r.paise < 0) / 100


def spent_by(rs: list[Row], key) -> list[tuple]:
    """[(key, rupees spent)], biggest first."""
    groups = defaultdict(list)
    for r in rs:
        groups[key(r)].append(r)
    totals = [(k, spent(g)) for k, g in groups.items()]
    return sorted(((k, v) for k, v in totals if v), key=lambda kv: -kv[1])


# --------------------------------------------------------------------------- the questions

@dataclass(frozen=True)
class Fact:
    """Something the answer must say: a number, plus words that show which number it is (any one of them)."""
    value: float | None  # None: naming it is enough ("which date...")
    labels: tuple[str, ...] = ()
    unit: str = "money"  # money | net (money whose sign matters) | count | pct
    named: bool = False  # the name is the answer ("which one..."), so a bare number is not enough


@dataclass(frozen=True)
class Question:
    id: str
    type: str
    text: str
    answers: tuple[tuple[Fact, ...], ...]  # usually one; more when a question can fairly be read in two ways
    reference: dict | str
    max_rows: int | None = 1  # a longer table buries the answer instead of giving it; None = any length


def one(value: float, unit: str = "money") -> tuple[tuple[Fact, ...], ...]:
    return ((Fact(value, unit=unit),),)


def all_of(*facts: Fact) -> tuple[tuple[Fact, ...], ...]:
    return (facts,)


def compared(a: Fact, b: Fact, which: bool = False) -> tuple[tuple[Fact, ...], ...]:
    """Both amounts, or just the difference. If the question asks which one is bigger, naming that one is enough."""
    answers = [(a, b), (Fact(abs(a.value - b.value)),)]
    if which:
        answers.append((replace(max(a, b, key=lambda f: f.value), named=True),))
    return tuple(answers)


def _month_labels(y: int, m: int) -> tuple[str, ...]:
    return f"{y}-{m:02d}", calendar.month_abbr[m], f"{m:02d}"


def _months(spans: list[tuple[int, int]], category: str | None = None) -> tuple[Fact, ...]:
    return tuple(Fact(spent(rows(month(y, m), category)), _month_labels(y, m)) for y, m in spans)


def _ranking(rs: list[Row], key, n: int | None = None) -> tuple[Fact, ...]:
    return tuple(Fact(v, (k,)) for k, v in spent_by(rs, key)[:n])


def _by_payee(r: Row) -> str:
    return r.payee


def _by_category(r: Row) -> str:
    return r.category


_Y2025, _Y2026 = year(2025), year(2026)
_SEP, _OCT = month(2026, 9), month(2026, 10)
_Q2, _Q3 = (date(2026, 4, 1), date(2026, 6, 30)), (date(2026, 7, 1), date(2026, 9, 30))
_FY26 = (date(2025, 4, 1), date(2026, 3, 31))  # FY2025-26
_FY27 = (date(2026, 4, 1), date(2026, 10, 31))  # FY2026-27, as far as the data goes
_FY27_LAST_YEAR = (date(2025, 4, 1), date(2025, 10, 31))
_FOOD = "Food & Dining"
_top_month_spans = sorted({(r.date.year, r.date.month) for r in ROWS}, key=lambda ym: -spent(rows(month(*ym))))[:3]
_busiest_day = spent_by(rows(_OCT), lambda r: r.date)[0][0]
_uber = Fact(paid(rows(_Y2026, payee="UBER")), ("uber",))
_rapido = paid(rows(_Y2026, payee="RAPIDO"))
_roppen = paid(rows(_Y2026, payee="ROPPEN"))  # Rapido's registered company name

TUNING = [
    # ---- totals
    Question("total-1", "totals", "How much did I spend in October 2026?",
             one(spent(rows(_OCT))), {"period": "2026-10"}),
    Question("total-2", "totals", "What was my total income in 2025?",
             one(earned(rows(_Y2025))), {"metric": "income", "period": "2025"}),
    Question("total-3", "totals", "How much money did I save in August 2026?",
             one(earned(rows(month(2026, 8))) - spent(rows(month(2026, 8))), "net"),
             {"metric": "savings", "period": "2026-08"}),
    Question("total-4", "totals", "How much have I invested in total?",
             one(invested(rows(EVER))), {"metric": "invested"}),
    Question("total-5", "totals", "How many transactions do I have in July 2026?",
             one(len(rows(month(2026, 7))), "count"), {"metric": "count", "period": "2026-07"}),
    # ---- categories
    Question("category-1", "categories", "How much did I spend on shopping in June 2026?",
             one(spent(rows(month(2026, 6), "Shopping"))), {"period": "2026-06", "categories": ["Shopping"]}),
    Question("category-2", "categories", "What did fuel cost me in 2025?",
             one(spent(rows(_Y2025, "Fuel"))), {"period": "2025", "categories": ["Fuel"]}),
    Question("category-3", "categories", "How much cash did I take out of ATMs in FY2025-26?",
             one(spent(rows(_FY26, "Cash Withdrawal"))), {"period": "FY2025-26", "categories": ["Cash Withdrawal"]}),
    Question("category-4", "categories", "Break down my October 2026 spending by category",
             all_of(*_ranking(rows(_OCT), _by_category)), {"period": "2026-10", "group_by": "category"}, None),
    Question("category-5", "categories", "How much did I spend on food each month in 2026?",
             all_of(*_months([(2026, m) for m in range(1, 11)], _FOOD)),
             {"period": "2026", "group_by": "month", "categories": [_FOOD]}, 10),
    # ---- payees
    Question("payee-1", "payees", "How much did I pay Zomato in 2026?",
             one(paid(rows(_Y2026, payee="ZOMATO"))), {"period": "2026", "payees": ["ZOMATO"]}),
    Question("payee-2", "payees", "How many times did I order from Blinkit in 2026?",
             one(len(rows(_Y2026, payee="BLINKIT")), "count"),
             {"metric": "count", "period": "2026", "payees": ["BLINKIT"]}),
    Question("payee-3", "payees", "What is my average Uber fare?",
             one(paid(rows(EVER, payee="UBER")) / len(rows(EVER, payee="UBER"))),
             {"metric": "average_payment", "payees": ["UBER"]}),
    Question("payee-4", "payees", "How much have I paid Ramesh Kumar so far?",
             one(paid(rows(EVER, payee="RAMESH KUMAR"))), {"payees": ["RAMESH KUMAR"]}),
    Question("payee-5", "payees", "What did I spend at Apollo Pharmacy last year?",
             one(paid(rows(_Y2025, payee="APOLLO"))), {"period": "last-year", "payees": ["APOLLO PHARMACY"]}),
    # ---- comparisons
    Question("compare-1", "comparisons", "Did I spend more on food in September or October 2026?",
             compared(*_months([(2026, 9), (2026, 10)], _FOOD), which=True),
             {"period": "2026-10", "compare": "previous_period", "categories": [_FOOD]}, 2),
    Question("compare-2", "comparisons", "Uber or Rapido: which one got more of my money in 2026?",
             compared(_uber, Fact(_rapido, ("rapido",)), which=True) + ((_uber, Fact(_rapido + _roppen, ("rapido",))),),
             {"period": "2026", "group_by": "payee", "payees": ["UBER", "RAPIDO"]}, 2),
    Question("compare-3", "comparisons", "How did my grocery spending in Q3 2026 compare with Q2 2026?",
             compared(Fact(spent(rows(_Q3, "Groceries")), ("2026-Q3", "Q3")),
                      Fact(spent(rows(_Q2, "Groceries")), ("2026-Q2", "Q2"))),
             {"period": "2026-Q3", "compare": "previous_period", "categories": ["Groceries"]}, 2),
    Question("compare-4", "comparisons",
             "How does my transport spending this financial year compare with the same months last year?",
             compared(Fact(spent(rows(_FY27, "Transport")), ("2026", "this", "current")),
                      Fact(spent(rows(_FY27_LAST_YEAR, "Transport")), ("2025", "last", "prev"))),
             {"period": "this-fy", "compare": "same_period_last_year", "categories": ["Transport"]}, 2),
    Question("compare-5", "comparisons", "How much did I earn in October 2026 compared with October 2025?",
             compared(Fact(earned(rows(_OCT)), ("2026",)), Fact(earned(rows(month(2025, 10))), ("2025",))),
             {"metric": "income", "period": "2026-10", "compare": "same_period_last_year"}, 2),
    # ---- top N
    Question("top-1", "top N", "What were my top 5 spending categories in 2026?",
             all_of(*_ranking(rows(_Y2026), _by_category, 5)), {"period": "2026", "group_by": "category", "top": 5}, 5),
    Question("top-2", "top N", "Which 3 payees did I spend the most with in October 2026?",
             all_of(*_ranking(rows(_OCT), _by_payee, 3)), {"period": "2026-10", "group_by": "payee", "top": 3}, 3),
    Question("top-3", "top N", "Which 3 months had the highest spending?",
             all_of(*_months(_top_month_spans)), {"group_by": "month", "top": 3}, 3),
    Question("top-4", "top N", "What are the top 5 places I spend on food?",
             all_of(*_ranking(rows(EVER, _FOOD), _by_payee, 5)),
             {"group_by": "payee", "categories": [_FOOD], "top": 5}, 5),
    Question("top-5", "top N", "Top 3 subscriptions by total amount paid",
             all_of(*_ranking(rows(EVER, "Subscriptions"), _by_payee, 3)),
             {"group_by": "payee", "categories": ["Subscriptions"], "top": 3}, 3),
    # ---- periods
    Question("period-1", "periods", "How much did I spend last month?",
             one(spent(rows(_OCT))), {"period": "last-month"}),
    Question("period-2", "periods", "What was my income in the last financial year?",
             one(earned(rows(_FY26))), {"metric": "income", "period": "last-fy"}),
    Question("period-3", "periods", "How much have I spent so far this financial year?",
             one(spent(rows(_FY27))), {"period": "this-fy"}),
    Question("period-4", "periods", "What did I spend in the first quarter of FY2026-27?",
             one(spent(rows(_Q2))), {"period": "2026-Q2"}),
    Question("period-5", "periods", "How much did I spend between 1 January and 15 March 2026?",
             one(spent(rows((date(2026, 1, 1), date(2026, 3, 15))))), {"period": "2026-01-01..2026-03-15"}),
    # ---- two questions in one
    Question("two-1", "two-part", "What were my income and my spending in September 2026?",
             all_of(Fact(earned(rows(_SEP)), ("income",)), Fact(spent(rows(_SEP)), ("spen", "expense"))),
             "SELECT SUM(income) AS income, SUM(spend) AS spending FROM txns WHERE month = '2026-09'", 2),
    Question("two-2", "two-part", "How much did I spend on food and how much on groceries in October 2026?",
             all_of(Fact(spent(rows(_OCT, _FOOD)), ("food",)), Fact(spent(rows(_OCT, "Groceries")), ("grocer",))),
             {"period": "2026-10", "group_by": "category", "categories": [_FOOD, "Groceries"]}, 2),
    Question("two-3", "two-part", "How much did I spend on Uber in 2026, and how many rides was that?",
             all_of(_uber, Fact(len(rows(_Y2026, payee="UBER")), ("ride", "count", "trip", "times"), "count")),
             "SELECT SUM(debit) AS uber_spent, COUNT(*) AS rides FROM txns WHERE counterparty LIKE '%UBER%' AND year = 2026", 2),
    Question("two-4", "two-part", "How much did I spend in FY2025-26, and which category was the biggest?",
             all_of(Fact(spent(rows(_FY26)), ("total",)), *_ranking(rows(_FY26), _by_category, 1)),
             {"period": "FY2025-26", "group_by": "category"}, 2),
    Question("two-5", "two-part", "How much did I invest and how much did I spend last quarter?",
             all_of(Fact(invested(rows(_Q3)), ("invest",)), Fact(spent(rows(_Q3)), ("spen", "expense"))),
             "SELECT SUM(invest) AS invested, SUM(spend) AS spent FROM txns WHERE quarter = '2026-Q3'", 2),
    # ---- things the form has no field for, so fintrack has to fall back to model-written SQL
    Question("free-1", "free-form", "What was my single largest payment in 2025?",
             one(max(-r.paise for r in rows(_Y2025) if r.kind != "transfer") / 100),
             "SELECT MAX(debit) AS largest FROM txns WHERE year = 2025 AND kind <> 'transfer'"),
    Question("free-2", "free-form", "How many Zomato orders over ₹400 did I have in 2026?",
             one(sum(-r.paise > 400_00 for r in rows(_Y2026, payee="ZOMATO")), "count"),
             "SELECT COUNT(*) AS orders FROM txns WHERE counterparty LIKE '%ZOMATO%' AND year = 2026 AND debit > 400"),
    Question("free-3", "free-form", "What percentage of my 2026 spending went on food?",
             one(100 * spent(rows(_Y2026, _FOOD)) / spent(rows(_Y2026)), "pct"),
             "SELECT 100.0 * SUM(CASE WHEN category = 'Food & Dining' THEN spend ELSE 0 END) / SUM(spend) AS pct "
             "FROM txns WHERE year = 2026"),
    Question("free-4", "free-form", "On which date did I spend the most in October 2026?",
             all_of(Fact(None, (_busiest_day.isoformat(), f"{_busiest_day.day} Oct", f"October {_busiest_day.day}"))),
             "SELECT date, SUM(spend) AS spent FROM txns WHERE month = '2026-10' GROUP BY date ORDER BY spent DESC LIMIT 1"),
    Question("free-5", "free-form", "How much did I spend on weekends in October 2026?",
             one(spent([r for r in rows(_OCT) if r.date.weekday() >= 5])),
             "SELECT SUM(spend) AS spent FROM txns WHERE month = '2026-10' AND weekday IN ('Sat', 'Sun')"),
]

_SHOPPING, _BILLS = "Shopping", "Bills & Utilities"
_AUG = month(2026, 8)
_FY26_Q2 = (date(2025, 7, 1), date(2025, 9, 30))
_least_month = min({(r.date.year, r.date.month) for r in ROWS}, key=lambda ym: spent(rows(month(*ym))))
_top_food_months = sorted(range(1, 11), key=lambda m: -spent(rows(month(2026, m), _FOOD)))[:3]
_top_month_2026 = max(range(1, 11), key=lambda m: spent(rows(month(2026, m))))
_eatclub = rows(_Y2026, payee="EATCLUB")
_uber_2026 = [-r.paise / 100 for r in rows(_Y2026, payee="UBER")]

HELD_OUT = [
    # ---- totals
    Question("total-6", "totals", "Total spending in March 2026?",
             one(spent(rows(month(2026, 3)))), {"period": "2026-03"}),
    Question("total-7", "totals", "What did I earn in December 2025?",
             one(earned(rows(month(2025, 12)))), {"metric": "income", "period": "2025-12"}),
    Question("total-8", "totals", "How much did I manage to save in 2025?",
             one(earned(rows(_Y2025)) - spent(rows(_Y2025)), "net"), {"metric": "savings", "period": "2025"}),
    Question("total-9", "totals", "What was my savings rate in June 2026?",
             one(100 * (1 - spent(rows(month(2026, 6))) / earned(rows(month(2026, 6)))), "pct"),
             {"metric": "savings_rate", "period": "2026-06"}),
    Question("total-10", "totals", "What was my account balance at the end of June 2026?",
             one([r for r in ROWS if r.date <= date(2026, 6, 30)][-1].balance / 100),
             {"metric": "balance", "period": "2026-06"}),
    # ---- categories
    Question("category-6", "categories", "What did I spend on medicines and health in 2026?",
             one(spent(rows(_Y2026, "Health & Medical"))), {"period": "2026", "categories": ["Health & Medical"]}),
    Question("category-7", "categories", "How much have insurance premiums cost me in total?",
             one(spent(rows(EVER, "Insurance"))), {"categories": ["Insurance"]}),
    Question("category-8", "categories", "Show me what I spent on each category in FY2025-26",
             all_of(*_ranking(rows(_FY26), _by_category)), {"period": "FY2025-26", "group_by": "category"}, None),
    Question("category-9", "categories", "My electricity bill for each month of 2026",
             all_of(*_months([(2026, m) for m in range(1, 11)], _BILLS)),
             {"period": "2026", "group_by": "month", "categories": [_BILLS]}, 10),
    Question("category-10", "categories", "How much did I spend on travel in FY2025-26?",
             one(spent(rows(_FY26, "Travel"))), {"period": "FY2025-26", "categories": ["Travel"]}),
    # ---- payees
    Question("payee-6", "payees", "How much money have I sent to Sunita Mehta in 2026?",
             one(paid(rows(_Y2026, payee="SUNITA MEHTA"))), {"period": "2026", "payees": ["SUNITA MEHTA"]}),
    Question("payee-7", "payees", "How often did I order from Zepto in 2026?",
             one(len(rows(_Y2026, payee="ZEPTO")), "count"), {"metric": "count", "period": "2026", "payees": ["ZEPTO"]}),
    Question("payee-8", "payees", "What's the total I've paid BESCOM?",
             one(paid(rows(EVER, payee="BESCOM"))), {"payees": ["BESCOM"]}),
    Question("payee-9", "payees", "What do I pay Swiggy Instamart on average per order?",
             one(paid(rows(EVER, payee="INSTAMART")) / len(rows(EVER, payee="INSTAMART"))),
             {"metric": "average_payment", "payees": ["SWIGGY INSTAMART"]}),
    Question("payee-10", "payees", "How much did I spend at Amazon in November 2025?",
             one(paid(rows(month(2025, 11), payee="AMAZON"))), {"period": "2025-11", "payees": ["AMAZON"]}),
    # ---- comparisons
    Question("compare-6", "comparisons", "Blinkit or Zepto: where did I spend more in 2026?",
             compared(Fact(paid(rows(_Y2026, payee="BLINKIT")), ("blinkit",)),
                      Fact(paid(rows(_Y2026, payee="ZEPTO")), ("zepto",)), which=True),
             {"period": "2026", "group_by": "payee", "payees": ["BLINKIT", "ZEPTO"]}, 2),
    Question("compare-7", "comparisons", "Compare my food spending in August 2026 with August 2025",
             compared(Fact(spent(rows(_AUG, _FOOD)), ("2026",)), Fact(spent(rows(month(2025, 8), _FOOD)), ("2025",))),
             {"period": "2026-08", "compare": "same_period_last_year", "categories": [_FOOD]}, 2),
    Question("compare-8", "comparisons", "How much did I spend in July 2026 compared with June 2026?",
             compared(*_months([(2026, 7), (2026, 6)])), {"period": "2026-07", "compare": "previous_period"}, 2),
    Question("compare-9", "comparisons", "Compare what I spent on shopping in Q2 2026 and in Q1 2026",
             compared(Fact(spent(rows(_Q2, _SHOPPING)), ("2026-Q2", "Q2")),
                      Fact(spent(rows((date(2026, 1, 1), date(2026, 3, 31)), _SHOPPING)), ("2026-Q1", "Q1"))),
             {"period": "2026-Q2", "compare": "previous_period", "categories": [_SHOPPING]}, 2),
    Question("compare-10", "comparisons", "Swiggy vs Zomato spending in 2026",  # with or without Swiggy Instamart
             (compared(Fact(paid(rows(_Y2026, payee="SWIGGY")), ("swiggy",)), Fact(paid(rows(_Y2026, payee="ZOMATO")), ("zomato",)))
              + compared(Fact(paid(rows(_Y2026, payee="SWIGGY")) + paid(rows(_Y2026, payee="INSTAMART")), ("swiggy",)),
                         Fact(paid(rows(_Y2026, payee="ZOMATO")), ("zomato",)))),
             {"period": "2026", "group_by": "payee", "payees": ["SWIGGY", "ZOMATO"]}, 3),
    # ---- top N
    Question("top-6", "top N", "Top 3 categories in September 2026 by spending",
             all_of(*_ranking(rows(_SEP), _by_category, 3)), {"period": "2026-09", "group_by": "category", "top": 3}, 3),
    Question("top-7", "top N", "My 5 biggest payees by amount spent in 2026",
             all_of(*_ranking(rows(_Y2026), _by_payee, 5)), {"period": "2026", "group_by": "payee", "top": 5}, 5),
    Question("top-8", "top N", "Which month did I spend the least in?",
             all_of(Fact(spent(rows(month(*_least_month))), _month_labels(*_least_month), named=True)), {"group_by": "month"}),
    Question("top-9", "top N", "What are the 2 grocery shops I spend the most at?",
             all_of(*_ranking(rows(EVER, "Groceries"), _by_payee, 2)),
             {"group_by": "payee", "categories": ["Groceries"], "top": 2}, 2),
    Question("top-10", "top N", "Top 3 months for food spending in 2026",
             all_of(*_months([(2026, m) for m in _top_food_months], _FOOD)),
             {"period": "2026", "group_by": "month", "categories": [_FOOD], "top": 3}, 3),
    # ---- periods
    Question("period-6", "periods", "How much did I spend last quarter?",
             one(spent(rows(_Q3))), {"period": "last-quarter"}),
    Question("period-7", "periods", "What have I earned this financial year so far?",
             one(earned(rows(_FY27))), {"metric": "income", "period": "this-fy"}),
    Question("period-8", "periods", "How much did I spend in the second quarter of FY2025-26?",
             one(spent(rows(_FY26_Q2))), {"period": "2025-Q3"}),
    Question("period-9", "periods", "What did I spend from 10 August to 20 September 2026?",
             one(spent(rows((date(2026, 8, 10), date(2026, 9, 20))))), {"period": "2026-08-10..2026-09-20"}),
    Question("period-10", "periods", "How much did I spend on groceries in the last 3 months?",
             # the three latest months of data, or three months back from today
             one(spent(rows((_AUG[0], EVER[1]), "Groceries"))) + one(spent(rows((date(2026, 8, 16), EVER[1]), "Groceries"))),
             {"period": "last-3-months", "categories": ["Groceries"]}),
    # ---- two questions in one
    Question("two-6", "two-part", "How much did I earn and how much did I spend in FY2025-26?",
             all_of(Fact(earned(rows(_FY26)), ("income", "earn")), Fact(spent(rows(_FY26)), ("spen", "expense"))),
             "SELECT SUM(income) AS income, SUM(spend) AS spent FROM txns WHERE fy = 'FY2025-26'", 2),
    Question("two-7", "two-part", "What did I spend on fuel and on transport in July 2026?",
             all_of(Fact(spent(rows(month(2026, 7), "Fuel")), ("fuel",)),
                    Fact(spent(rows(month(2026, 7), "Transport")), ("transport",))),
             {"period": "2026-07", "group_by": "category", "categories": ["Fuel", "Transport"]}, 2),
    Question("two-8", "two-part", "How many times did I order from Eatclub in 2026, and what did it cost in total?",
             all_of(Fact(len(_eatclub), ("count", "order", "times"), "count"), Fact(paid(_eatclub), ("cost", "total", "spen", "paid"))),
             "SELECT COUNT(*) AS orders, SUM(debit) AS total_cost FROM txns WHERE counterparty LIKE '%EATCLUB%' AND year = 2026", 2),
    Question("two-9", "two-part", "What did I spend in September 2026, and how much of that was rent?",
             all_of(Fact(spent(rows(_SEP)), ("total", "spen")), Fact(spent(rows(_SEP, "Rent & Home")), ("rent",))),
             "SELECT SUM(spend) AS total, SUM(CASE WHEN category = 'Rent & Home' THEN spend ELSE 0 END) AS rent "
             "FROM txns WHERE month = '2026-09'", 2),
    Question("two-10", "two-part", "How much did I spend in 2026, and which month was the highest?",
             all_of(Fact(spent(rows(_Y2026)), ("total",)),
                    Fact(spent(rows(month(2026, _top_month_2026))), _month_labels(2026, _top_month_2026), named=True)),
             "SELECT month, SUM(spend) AS spent, (SELECT SUM(spend) FROM txns WHERE year = 2026) AS total FROM txns "
             "WHERE year = 2026 GROUP BY month ORDER BY spent DESC LIMIT 1", 2),
    # ---- things the form has no field for
    Question("free-6", "free-form", "What was my cheapest Uber ride in 2026?",
             one(min(_uber_2026)), "SELECT MIN(debit) AS cheapest FROM txns WHERE counterparty LIKE '%UBER%' AND year = 2026"),
    Question("free-7", "free-form", "How many payments of more than ₹5,000 did I make in September 2026?",
             one(sum(-r.paise > 5_000_00 for r in rows(_SEP)), "count"),
             "SELECT COUNT(*) AS payments FROM txns WHERE month = '2026-09' AND debit > 5000"),
    Question("free-8", "free-form", "What share of my 2026 income did I invest?",
             one(100 * invested(rows(_Y2026)) / earned(rows(_Y2026)), "pct"),
             "SELECT 100.0 * SUM(invest) / SUM(income) AS pct FROM txns WHERE year = 2026"),
    Question("free-9", "free-form", "How much have I spent on Sundays in 2026?",
             one(spent([r for r in rows(_Y2026) if r.date.weekday() == 6])),
             "SELECT SUM(spend) AS spent FROM txns WHERE year = 2026 AND weekday = 'Sun'"),
    Question("free-10", "free-form", "How many different places did I buy food from in 2026?",
             one(len({r.payee for r in rows(_Y2026, _FOOD)}), "count"),
             "SELECT COUNT(DISTINCT counterparty) AS places FROM txns WHERE category = 'Food & Dining' AND year = 2026"),
]
SETS = {"held-out": HELD_OUT, "tuning": TUNING}
QUESTIONS = HELD_OUT + TUNING
TYPES = list(dict.fromkeys(q.type for q in QUESTIONS))
