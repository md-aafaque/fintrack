"""Ask questions in plain English.

Reliability first. A small local model is better at *understanding* a question than at writing
correct SQL. So the model only fills in a small structured query - metric, period, comparison,
grouping, categories, payees - whose JSON schema it cannot violate. Deterministic code then
resolves "last month" / "FY2025-26" into dates, builds the SQL, runs like-for-like comparisons and
writes the answer sentence from the real numbers. evals/ measures how well this works.

Questions the form cannot express fall back to model-written SQL, clearly labelled, with the SQL
shown. A small model rarely admits that a question doesn't fit and fills in the closest form instead,
so code checks that too: weekends, exclusions, percentages, or any number in the question that the
form doesn't account for. Code reads two things by itself: "orders over 400" and "my largest payment".
Everything runs on a read-only in-memory SQLite copy (an authorizer blocks all but SELECT).
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
from dataclasses import asdict, dataclass, field, replace
from datetime import date, timedelta

import pandas as pd

from . import analytics as an
from .categorize import Category
from .llm import LLMError, Ollama
from .narration import display_name
from .util import fmt_date, fmt_inr, fy_label

_SRC_COLUMNS = {
    "txn_id": "id", "date": "date", "day_seq": "day_seq", "year": "year", "month": "month", "quarter": "quarter",
    "fy": "fy", "weekday": "weekday", "account": "account", "counterparty": "counterparty",
    "narration": "narration", "channel": "channel", "category": "category", "kind": "kind", "debit": "debit",
    "credit": "credit", "amount": "amount", "spend": "spend", "income": "income", "invest": "invest",
    "balance": "balance",
}
_ALLOWED_ACTIONS = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION,
                    getattr(sqlite3, "SQLITE_RECURSIVE", 33)}
_MONEY_WORDS = re.compile(r"spen|income|paid|pay|amount|total|sav|debit|credit|balance|invest|receiv|cost|"
                          r"this_year|last_year|value|sum|avg|average|net|out|in$", re.I)


# --------------------------------------------------------------------------- database

def _authorizer(action, *_args):
    return sqlite3.SQLITE_OK if action in _ALLOWED_ACTIONS else sqlite3.SQLITE_DENY


def build_db(edf: pd.DataFrame) -> sqlite3.Connection:
    # The web server builds this once and answers each request on a new thread, so it must not be tied to
    # the thread that made it. Callers use it one question at a time (see App.ask in server.py).
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    df = edf[list(_SRC_COLUMNS)].rename(columns=_SRC_COLUMNS)
    df.to_sql("txns", conn, index=False)
    conn.set_authorizer(_authorizer)  # from here on: read-only, no ATTACH/PRAGMA/writes
    return conn


def run_sql(conn: sqlite3.Connection, sql: str, max_rows: int = 500, timeout: float = 5.0) -> pd.DataFrame:
    sql = sql.strip().rstrip(";").strip()
    if not re.match(r"(?is)^(select|with)\b", sql):
        raise ValueError("Only SELECT queries are allowed.")
    deadline = time.monotonic() + timeout
    conn.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 10_000)
    try:
        cur = conn.execute(sql)
        cols = [d[0] for d in cur.description or []]
        rows = cur.fetchmany(max_rows)
    finally:
        conn.set_progress_handler(None, 0)
    return pd.DataFrame(rows, columns=cols)


def extract_sql(text: str) -> str:
    m = re.search(r"```(?:sql|sqlite)?\s*(.*?)```", text, re.S | re.I)
    body = m.group(1) if m else text
    m = re.search(r"(?is)\b(with|select)\b.*", body)
    if not m:
        raise LLMError("The model did not return a query.")
    return m.group(0).split(";")[0].strip()


def display_frame(df: pd.DataFrame) -> pd.DataFrame:
    """Format money as ₹ with Indian grouping and percentages with %, leave counts alone.

    Money is recognised by name (spent, income, paid...) or, failing that, by being a
    non-integer-typed column - ROUND() on money returns floats while COUNT() returns ints."""
    out = df.copy()
    for col in out.columns:
        s = out[col]
        name = str(col)
        if not pd.api.types.is_numeric_dtype(s) or pd.api.types.is_bool_dtype(s):
            continue
        if re.search(r"(?i)pct|percent|rate|share|change", name):
            out[col] = [f"{v:+.0f}%" if "change" in name.lower() and pd.notna(v) else
                        f"{v:.1f}%" if pd.notna(v) else "-" for v in s]
        elif re.fullmatch(r"(?i)year|n|month|day|week", name) or re.search(
                r"(?i)count|times|payments|num_|_n$|transactions|txns", name):
            continue
        elif pd.api.types.is_integer_dtype(s) and re.search(r"(?i)days|orders|trips|visits|number|how_many", name):
            continue  # days_without_spending is a count, although it says "spending"
        elif _MONEY_WORDS.search(name) or pd.api.types.is_float_dtype(s):
            out[col] = [fmt_inr(v) if pd.notna(v) else "-" for v in s]
    return out


def in_words(result: pd.DataFrame) -> str:
    """What a free-form query found, to go with its table. The model used to write this line, and often
    contradicted the numbers ("No matching data was found", next to the right total)."""
    table = display_frame(result)
    if len(table) > 1 or len(table.columns) > 4:
        return f"{len(table):,} result{'s' if len(table) > 1 else ''}:"

    def label(col) -> str:
        name = str(col).replace("_", " ").strip()
        return name if re.fullmatch(r"[A-Za-z][\w %]*", name) else "result"  # not "SUM(debit)"

    def value(v) -> str:
        try:
            return fmt_date(date.fromisoformat(v)) if str(v).count("-") == 2 else str(v)
        except ValueError:
            return str(v)

    text = "; ".join(f"{label(c)}: {value(v)}" for c, v in zip(table.columns, table.iloc[0]))
    return f"{text[0].upper()}{text[1:]}."


def _empty(df: pd.DataFrame | None) -> bool:
    return df is None or df.empty or bool(df.isna().all().all())


# --------------------------------------------------------------------------- structured queries

METRICS = {  # key: (SQL expression, label, value kind)
    "spend": ("SUM(spend)", "Spending", "money"),
    "income": ("SUM(income)", "Income", "money"),
    "savings": ("SUM(income) - SUM(spend)", "Savings", "money"),
    "savings_rate": ("100.0 * (SUM(income) - SUM(spend)) / NULLIF(SUM(income), 0)", "Savings rate", "pct"),
    "invested": ("SUM(invest)", "Invested", "money"),
    "money_out": ("SUM(CASE WHEN kind <> 'transfer' THEN debit ELSE 0 END)", "Money out", "money"),
    "money_in": ("SUM(CASE WHEN kind <> 'transfer' THEN credit ELSE 0 END)", "Money in", "money"),
    "count": ("COUNT(*)", "Transactions", "count"),
    "average_payment": ("AVG(CASE WHEN debit > 0 THEN debit END)", "Average payment", "money"),
}
COMPARE = ["previous_period", "same_period_last_year"]
GROUPS = {"category": "category", "payee": "counterparty", "month": "month", "year": "year", "weekday": "weekday"}
_WEEKDAY_ORDER = ("CASE weekday WHEN 'Mon' THEN 1 WHEN 'Tue' THEN 2 WHEN 'Wed' THEN 3 WHEN 'Thu' THEN 4 "
                  "WHEN 'Fri' THEN 5 WHEN 'Sat' THEN 6 ELSE 7 END")
PERIOD_WORDS = ["this-month", "last-month", "this-quarter", "last-quarter", "this-year", "last-year", "ytd",
                "this-fy", "last-fy", "last-week", "last-7-days", "last-3-months", "last-12-months", "all"]


@dataclass
class QuerySpec:
    metric: str = "spend"
    also: str = "none"  # a second metric, for "what were my income and spending"
    period: str = "all"  # or two, to compare: "2026-03,2026-07"
    compare: str = "none"
    group_by: str = "none"
    categories: list[str] = field(default_factory=list)
    payees: list[str] = field(default_factory=list)
    top: int = 0
    # these two are read from the question by code, not by the model
    limit: tuple[str, float] | None = None  # "orders over 400" is (">", 400)
    pick: str = ""  # a key of PICKS: single payments instead of a total

    @classmethod
    def from_json(cls, data: dict, cats: dict[str, Category]) -> "QuerySpec":
        q = cls()
        metric = str(data.get("metric", "spend"))
        q.metric = metric if metric in METRICS or metric in ("balance", "other") else "other"
        q.also = data.get("also") if data.get("also") in METRICS and data.get("also") != metric else "none"
        q.period = str(data.get("period") or "all")
        q.compare = data.get("compare") if data.get("compare") in COMPARE and "," not in q.period else "none"
        q.group_by = data.get("group_by") if data.get("group_by") in GROUPS else "none"
        q.categories = [c for c in data.get("categories") or [] if c in cats]
        for payee in data.get("payees") or []:
            payee = re.sub(r"[^A-Z0-9 &.'-]", "", str(payee).upper()).strip()
            category = _category_named(payee, cats)
            if category:  # "top 3 subscriptions" sometimes puts SUBSCRIPTIONS under payees
                q.categories += [category] if category not in q.categories else []
            elif len(payee) >= 2:
                q.payees.append(payee)
        try:
            q.top = max(0, min(100, int(data.get("top") or 0)))
        except (TypeError, ValueError):
            q.top = 0
        if q.group_by == "none" and q.compare == "none" and "," not in q.period:
            # "food and groceries": show each one (the sentence adds the total), not only their sum
            q.group_by = "payee" if len(q.payees) > 1 else "category" if len(q.categories) > 1 else "none"
        return q

    def describe(self) -> str:
        periods = [p.strip() for p in self.period.split(",")]
        period = " vs ".join(p.replace("-", " ") if re.match(r"[a-z]", p) else p for p in periods)
        names = [METRICS.get(m, ("", m, ""))[1] or m for m in (self.metric, self.also) if m != "none"]
        bits = [" and ".join(names), period]
        if self.categories:
            bits.append(", ".join(self.categories))
        if self.payees:
            bits.append("payees: " + ", ".join(self.payees))
        if self.group_by != "none":
            bits.append(f"by {self.group_by}")
        if self.compare != "none":
            bits.append("vs " + self.compare.replace("_", " "))
        if self.pick:
            bits[0] = f"{self.pick} {f'{self.top} payments' if self.top > 1 else 'payment'}"
        elif self.top:
            bits.append(f"top {self.top}")
        if self.limit:
            bits.append(_limit_words(self.limit))
        return " · ".join(bits)

    def for_model(self) -> str:
        """The form as the model fills it in."""
        return json.dumps({k: v for k, v in asdict(self).items() if k not in ("limit", "pick")})


def _limit_words(limit: tuple[str, float]) -> str:
    words = {">": "over", ">=": "of at least", "<": "under", "<=": "of at most"}
    return f"payments {words[limit[0]]} {fmt_inr(limit[1])}"


def _category_named(text: str, cats: dict[str, Category]) -> str | None:
    """The category that a word means: SUBSCRIPTION -> Subscriptions, FOOD -> Food & Dining."""
    def key(s: str) -> str:
        return re.sub(r"[^a-z]", "", s.lower()).removesuffix("s").replace("person", "people")

    return next((name for name in cats if key(text) and key(text) in map(key, (name, *name.split("&")))), None)


PICKS = {"largest": "debit DESC, date DESC", "smallest": "debit, date DESC",
         "last": "date DESC, day_seq DESC", "first": "date, day_seq"}


def _q(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def _metric(q: QuerySpec) -> tuple[str, str, str]:
    if q.payees and q.metric == "spend":  # "how much did I pay X" - includes investments, EMIs...
        return "SUM(debit)", "Paid", "money"
    return METRICS.get(q.metric, ("", "Balance", "money"))


def build_sql(q: QuerySpec, start: date, end: date) -> str:
    expr, _, kind = _metric(q)
    value = expr if kind == "count" else f"ROUND({expr}, {1 if kind == 'pct' else 0})"
    where = [f"date BETWEEN '{start.isoformat()}' AND '{end.isoformat()}'"]
    if q.categories:
        where.append(f"category IN ({', '.join(_q(c) for c in q.categories)})")
    if q.payees:
        ors = []
        for p in q.payees:
            like = _q(f"%{p}%")
            ors += [f"UPPER(counterparty) LIKE {like}", f"UPPER(narration) LIKE {like}"]
        where.append("(" + " OR ".join(ors) + ")")
    if q.limit or q.pick:
        where.append("debit > 0 AND kind <> 'transfer'")
    if q.limit:
        where.append(f"debit {q.limit[0]} {q.limit[1]}")
    cond = " AND ".join(where)
    if q.pick:
        return (f"SELECT date, counterparty AS payee, ROUND(debit, 0) AS value FROM txns WHERE {cond} "
                f"ORDER BY {PICKS[q.pick]} LIMIT {q.top or 1}")
    col = GROUPS.get(q.group_by)
    if col is None:
        return f"SELECT {value} AS value FROM txns WHERE {cond}"
    order = {"month": "month", "year": "year", "weekday": _WEEKDAY_ORDER}.get(q.group_by, "value DESC")
    if q.top:
        order = "value DESC"
    sql = f"SELECT {col} AS {q.group_by}, {value} AS value FROM txns WHERE {cond} GROUP BY {col}"
    if q.group_by in ("category", "payee"):
        sql += " HAVING value <> 0"
    sql += f" ORDER BY {order}"
    if q.top:
        sql += f" LIMIT {q.top}"
    return sql


def resolve_period(text: str, today: date, data_min: date, data_max: date, fy_start: int = 4) -> an.Period:
    """Raises ValueError for a period it can't read. Using all the data instead would look like an answer."""
    s = (text or "all").strip().lower().replace(" ", "-").replace("_", "-")
    if s in ("all", "all-time", "ever", "total", "overall", ""):
        p = an.custom_period(data_min, data_max)
        return an.Period(p.start, p.end, "custom", "all your data", "all data")
    m = re.fullmatch(r"(?:last|past)-(\d{1,2})-months?", s)
    if m:
        n = int(m[1])
        end = min(data_max, today)
        y, mo = end.year, end.month - (n - 1)
        while mo < 1:
            y, mo = y - 1, mo + 12
        p = an.custom_period(date(y, mo, 1), end)
        return an.Period(p.start, p.end, "custom", f"the last {n} months", f"last {n} months")
    if re.fullmatch(r"(?:last|past)-\d+-(day|week)s?", s):
        today = min(data_max, today)  # the last days that there is data for, like the months above
    return an.parse_period(s, today, fy_start)


def form_periods(q: QuerySpec, today: date, data_min: date, data_max: date,
                 fy_start: int = 4) -> list[tuple[str, an.Period]]:
    """The period in a form, or the two to compare. Raises ValueError for anything else."""
    texts = [t.strip("- ") for t in q.period.strip().lower().replace(" ", "-").split(",")]
    periods = [(t, resolve_period(t, today, data_min, data_max, fy_start)) for t in texts]
    if len(periods) > 2 or any(p.start.year < 1900 for _, p in periods):  # a small model may write 0001-01-01
        raise ValueError(f"Not one or two periods: {q.period}")
    return periods


_CURRENT_PERIODS = {"this-month", "this-quarter", "this-year", "ytd", "this-fy", "fytd"}


def _latest_equivalent(spec: str, data_max: date, fy_start: int) -> an.Period:
    if "month" in spec:
        return an.month_period(data_max.year, data_max.month)
    if "quarter" in spec:
        return an.quarter_period(data_max.year, (data_max.month - 1) // 3 + 1)
    if "fy" in spec:
        start_year = data_max.year if data_max.month >= fy_start else data_max.year - 1
        return an.fy_period(start_year, fy_start)
    return an.year_period(data_max.year)


def _subject(q: QuerySpec, label: str) -> str:
    if q.limit:
        return f"{_subject(replace(q, limit=None), label)} ({_limit_words(q.limit)})"
    cats = ", ".join(q.categories)
    payees = ", ".join(display_name(p) for p in q.payees)
    if q.metric == "spend":
        if payees:
            return f"Paid to {payees}" + (f" ({cats})" if cats else "")
        return f"Spending on {cats}" if cats else "Spending"
    if q.metric in ("income", "money_in"):
        src = ", ".join(x for x in (cats, payees) if x)
        return f"{label} from {src}" if src else label
    if q.metric == "invested":
        extra = ", ".join(c for c in q.categories if c != "Investments")
        return "Invested" + (f" in {extra}" if extra else "") + (f" with {payees}" if payees else "")
    if q.metric == "count":
        return "Transactions" + (f" with {payees}" if payees else "") + (f" in {cats}" if cats else "")
    return label + (f" for {cats}" if cats else "") + (f" with {payees}" if payees else "")


def _when(label: str) -> str:
    if label == "all data":
        return "across all your data"
    dash = " – "
    if label[:1].isdigit() and dash in label:
        return "from " + label.replace(dash, " to ")
    return f"on {label}" if re.match(r"\d{1,2} ", label) else f"in {label}"


def _is_partial(p: an.Period, start: date, end: date) -> bool:
    return (start, end) != (p.start, p.end) and p.label != "all your data" and "last " not in p.label


def _covered(p: an.Period, start: date, end: date) -> str:
    """The period's name, or its dates if the statements cover only part of it."""
    return f"{fmt_date(start)} – {fmt_date(end)}" if _is_partial(p, start, end) else p.short


def _pretty_key(group: str, value) -> str:
    if group == "month" and isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}", value):
        return date.fromisoformat(value + "-01").strftime("%b %Y")
    if group == "payee" and isinstance(value, str):
        return display_name(value)
    return str(value)


def _fmt(v, kind: str) -> str:
    if v is None or (isinstance(v, float) and v != v):
        return "-"
    if kind == "pct":
        return f"{v:.1f}%"
    if kind == "count":
        return f"{int(v):,}"
    return fmt_inr(v)


@dataclass
class StructuredResult:
    table: pd.DataFrame
    sql: str
    text: str


def run_structured(conn: sqlite3.Connection, q: QuerySpec, today: date, data_min: date, data_max: date,
                   fy_start: int = 4) -> StructuredResult:
    periods = sorted(form_periods(q, today, data_min, data_max, fy_start), key=lambda x: x[1].start)
    (spec, p), other = periods[-1], None
    if len(periods) == 2:
        other = periods[0][1]
        if q.group_by in ("month", "year"):
            q = replace(q, group_by="none")  # the two periods are the groups
        for compare, base in zip(COMPARE, (p.prev(), p.last_year())):
            if (base.start, base.end) == (other.start, other.end):  # then it is an ordinary like-for-like comparison
                q, other = replace(q, compare=compare), None
                break
    start, end = max(p.start, data_min), min(p.end, data_max)
    lead = ""
    if start > end and spec in _CURRENT_PERIODS and p.start > data_max:
        # "this month" before this month's statement is imported: use the latest data instead
        latest = _latest_equivalent(spec, data_max, fy_start)
        lead = f"No statements for {p.label} yet, so this uses {latest.label} (your latest data). "
        p = latest
        start, end = max(p.start, data_min), min(p.end, data_max)
    if start > end:
        return StructuredResult(pd.DataFrame(), "", f"No data for {p.label}: your statements cover "
                                f"{fmt_date(data_min)} to {fmt_date(data_max)}.")
    if other is not None and (max(other.start, data_min), min(other.end, data_max)) == (start, end):
        other = None  # the same days twice
    if q.pick:
        res = _single_payments(conn, q, start, end, _when(_covered(p, start, end)))
        return replace(res, text=lead + res.text)
    figures = [replace(q, metric=m) for m in (q.metric, q.also) if m != "none"]
    parts = [_figure(conn, f, p, other, start, end, data_min, data_max) for f in figures]
    table = parts[0].table if len(parts) == 1 else _side_by_side(parts, [_metric(f) for f in figures])
    return StructuredResult(table, ";\n".join(x.sql for x in parts), lead + " ".join(x.text for x in parts))


def _single_payments(conn: sqlite3.Connection, q: QuerySpec, start: date, end: date, when: str) -> StructuredResult:
    sql = build_sql(q, start, end)
    df = run_sql(conn, sql)
    what = f"{len(df)} payments" if len(df) > 1 else "payment"
    if q.payees:
        what += " to " + ", ".join(display_name(p) for p in q.payees)
    if q.categories:
        what += " on " + ", ".join(q.categories)
    if q.limit:
        what += f" ({_limit_words(q.limit)})"
    if df.empty:
        return StructuredResult(df, sql, f"No {what} {when}.")
    df = pd.DataFrame({"Date": [fmt_date(date.fromisoformat(d)) for d in df["date"]],
                       "Payee": [display_name(p) for p in df["payee"]], "Paid": df["value"]})
    shown = "; ".join(f"{fmt_inr(r.Paid)} to {r.Payee} on {r.Date}" for r in df.head(3).itertuples())
    more = f"; and {len(df) - 3} more" if len(df) > 3 else ""
    return StructuredResult(df, sql, f"{q.pick.capitalize()} {what} {when}: {shown}{more}.")


def _figure(conn: sqlite3.Connection, q: QuerySpec, p: an.Period, other: an.Period | None, start: date, end: date,
            data_min: date, data_max: date) -> StructuredResult:
    """One metric over start..end of a period, compared with an earlier or another period if asked."""
    partial, cur_label = _is_partial(p, start, end), _covered(p, start, end)

    if q.metric == "balance":
        sql = ("SELECT account, balance FROM (SELECT account, balance, ROW_NUMBER() OVER (PARTITION BY account "
               f"ORDER BY date DESC, day_seq DESC) AS rn FROM txns WHERE date <= '{end.isoformat()}' "
               "AND balance IS NOT NULL) WHERE rn = 1")
        df = run_sql(conn, sql)
        total = float(df["balance"].sum()) if not df.empty else 0.0
        return StructuredResult(df, sql, f"Balance on {fmt_date(end)}: {fmt_inr(total)}.")

    _, label, kind = _metric(q)
    what = _subject(q, label)

    # like-for-like comparison window: same day offsets inside the earlier period, trimmed so that
    # both windows lie inside the data you have (e.g. Apr-Oct vs Apr-Oct if last year starts in April)
    window = None
    note = ""
    if other is not None:
        ws, we = max(other.start, data_min), min(other.end, data_max)
        if ws <= we:
            window = (other, ws, we)
        else:
            note = f" There is no data for {other.label}."
    elif q.compare != "none" and q.group_by not in ("month", "year") and p.label != "all your data":
        base = p.prev() if q.compare == "previous_period" or p.kind in ("year", "fy") else p.last_year()
        ws, we = an.matching_window(p, start, end, base)
        if ws < data_min <= we:
            shift = (data_min - ws).days
            ws, start, partial = data_min, start + timedelta(days=shift), True
        if ws >= data_min and we <= data_max and start <= end:
            window = (base, ws, we)
        else:
            note = " There is no data for the earlier period, so nothing to compare with."
    if partial:
        cur_label = f"{fmt_date(start)} – {fmt_date(end)}"

    sql = build_sql(q, start, end)
    cur = run_sql(conn, sql)
    sqls = [sql]
    prev, prev_label = None, ""
    if window is not None:
        base, ws, we = window
        sql2 = build_sql(q, ws, we)
        prev = run_sql(conn, sql2)
        sqls.append(sql2)
        whole = (ws, we) == (base.start, base.end) if other is not None else not partial
        prev_label = base.short if whole else f"{fmt_date(ws)} – {fmt_date(we)}"

    group = q.group_by if q.group_by in GROUPS else None
    when = _when(cur_label)
    if group is None:
        v = cur["value"].iat[0] if not cur.empty else None
        if v is None and kind == "money" and q.metric != "average_payment":
            v = 0  # the sum of no payments
        if prev is None:
            table = pd.DataFrame({label: [v]})
            text = f"{what} {when}: {_fmt(v, kind)}.{note}"
        else:
            pv = prev["value"].iat[0] if not prev.empty else None
            ch = an.change(v or 0, pv) if pv is not None else None
            table = pd.DataFrame({cur_label: [v], prev_label: [pv],
                                  "change_pct": [ch * 100 if ch is not None else None]})
            text = f"{what}: {_fmt(v, kind)} {when}, compared with {_fmt(pv, kind)} {_when(prev_label)}"
            if ch is not None and abs(ch) >= 0.005:
                text += f" ({'up' if ch > 0 else 'down'} {abs(ch) * 100:.0f}%)."
            else:
                text += " (about the same)."
        return StructuredResult(table, ";\n".join(sqls), text)

    title = {"payee": "Payee", "category": "Category", "month": "Month", "year": "Year", "weekday": "Day"}[group]
    cur[group] = [_pretty_key(group, v) for v in cur[group]]
    cur = cur.rename(columns={group: title, "value": cur_label if prev is not None else label})
    if prev is not None:
        prev[group] = [_pretty_key(group, v) for v in prev[group]]
        prev = prev.rename(columns={group: title, "value": prev_label})
        table = cur.merge(prev, on=title, how="outer")
        table[[cur_label, prev_label]] = table[[cur_label, prev_label]].fillna(0)
        table["change_pct"] = [an.change(a, b) * 100 if an.change(a, b) is not None else None
                               for a, b in zip(table[cur_label], table[prev_label])]
        if group in ("category", "payee"):
            table = table.sort_values(cur_label, ascending=False)
        if q.top:
            table = table.head(q.top)
        table = table.reset_index(drop=True)
        tot_c, tot_p = table[cur_label].sum(), table[prev_label].sum()
        diff = table[cur_label] - table[prev_label]
        text = f"{what} by {group}, {cur_label} vs {prev_label}"
        if kind != "pct":
            ch = an.change(tot_c, tot_p)
            text += f": {_fmt(tot_c, kind)} vs {_fmt(tot_p, kind)}" + (f" ({ch * 100:+.0f}%)" if ch is not None else "")
        if len(table) > 1 and diff.max() > 0:
            i = diff.idxmax()
            text += f". Biggest increase: {table.at[i, title]} (+{_fmt(diff[i], kind)})"
        if len(table) > 1 and diff.min() < 0:
            i = diff.idxmin()
            text += f"; biggest decrease: {table.at[i, title]} ({_fmt(diff[i], kind)})"
        return StructuredResult(table, ";\n".join(sqls), text + ".")

    col = label
    if cur.empty or cur[col].isna().all():  # no rows, or for example a savings rate without any income
        return StructuredResult(cur.head(0), sql, f"No matching transactions {when}.{note}")
    adds_up = q.metric not in ("average_payment", "savings_rate")
    if group in ("month", "year", "weekday") and not q.top:
        hi, lo = cur[col].idxmax(), cur[col].idxmin()
        text = (f"{what} by {group} {when}: highest {cur.at[hi, title]} ({_fmt(cur.at[hi, col], kind)}), "
                f"lowest {cur.at[lo, title]} ({_fmt(cur.at[lo, col], kind)})")
        if kind == "money":
            text += f", average {_fmt(cur[col].mean(), kind)}"
    else:
        top = ", ".join(f"{r[title]} ({_fmt(r[col], kind)})" for _, r in cur.head(3).iterrows())
        text = f"{what} by {group} {when}: " + top
        if adds_up and len(cur) > 3 and not q.top:
            text += f"; {len(cur)} in all, totalling {_fmt(cur[col].sum(), kind)}"
        elif adds_up and len(cur) > 1 and not q.top:
            text += f", {_fmt(cur[col].sum(), kind)} in total"
    return StructuredResult(cur, sql, text + "." + note)


def _side_by_side(parts: list[StructuredResult], metrics: list[tuple[str, str, str]]) -> pd.DataFrame:
    """One table for two figures: Income | Spending, or Month | Income | Spending."""
    a, b = (x.table for x in parts)
    if a.empty or b.empty:
        return b if a.empty else a
    shared, key = set(a.columns) & set(b.columns), a.columns[0]
    if not shared:
        return pd.concat([a, b], axis=1)
    if shared == {key} and key == b.columns[0]:
        order = list(dict.fromkeys([*a[key], *b[key]]))
        return a.set_index(key).join(b.set_index(key), how="outer").reindex(order).reset_index()
    rows = []  # two comparisons have the same columns, so they go one above the other
    for table, (_, label, kind) in zip((a, b), metrics):
        amounts = [c for c in table.select_dtypes("number") if c != "change_pct"]
        shown = table.assign(**{c: [_fmt(v, kind) for v in table[c]] for c in amounts})
        shown.insert(0, "Figure", label)
        rows.append(shown)
    return pd.concat(rows, ignore_index=True)


# --------------------------------------------------------------------------- does the form fit the question?

_PAYMENT = "(?:payment|transaction|purchase|order|bill)"
# "orders over 400", "payments of at least Rs 1.5 lakh"; but "payments over 2025" and "orders over 2 years" are times
_LIMIT = re.compile(rf"""(?ix)
    (?P<on>\bon\s(?:my\s|all\s)?)? \b (?P<noun>{_PAYMENT}s?) \s (?:(?:of|that|which|were|was|are|is|worth|costing)\s)*
    (?P<word>over|above|more\sthan|exceeding|at\sleast|under|below|less\sthan|at\smost) \s
    (?:₹\s?|rs\.?\s?|inr\s|(?!20[1-3]\d\b)) (?P<amount>\d[\d,]*(?:\.\d+)?)
    (?:\s?(?P<unit>k|thousand|l|lakhs?|cr|crores?))?
    (?![.,]?\w|\s(?:day|week|month|year|time))""")
_LIMIT_OPS = {"at least": ">=", "under": "<", "below": "<", "less than": "<", "at most": "<="}
_PICK_WORDS = {**dict.fromkeys(["largest", "biggest", "highest", "costliest", "expensive"], "largest"),
               **dict.fromkeys(["smallest", "lowest", "cheapest"], "smallest"),
               **dict.fromkeys(["last", "latest", "recent"], "last"), "first": "first"}
_PICK = re.compile(rf"""(?ix)
    # my largest payment, the last 5 Swiggy orders; but not "last month's payments" or "my biggest expense category"
    (?:\b when \s (?:was|were) \s (?:my\s|the\s)?)?
        (?<!least\s)(?<!second\s)(?<!third\s)(?<!2nd\s)(?<!3rd\s) \b (?:(?P<n_a>\d{{1,2}})\s)? (?:most\s)?
        (?P<a>{'|'.join(_PICK_WORDS)}) \s (?:(?P<n_b>\d{{1,2}})\s)?
        (?P<rest> (?:(?!month|quarter|year|fy|financial|week|day|(?:in|on|to|from|for|and|with)\s)\S+\s){{0,2}}?
            (?:expense|{_PAYMENT}(?P<many_a>s)?) ) \b (?!\s(?:categor|type|month|payee|merchant))
    # which 5 payments were the largest
    | \b (?:(?P<n_c>\d{{1,2}})\s)? (?P<noun>{_PAYMENT}(?P<many_b>s)?) \s (?:were|was|are|is) \s (?:the\s|my\s)?
        (?P<b>largest|biggest|highest|smallest|lowest|cheapest) \b
    # when did I last pay rent, the last time I paid rent
    | \b when \s (?:did|was) \s (?:\w+\s){{1,2}}? (?P<c>last|first) (?:\stime)? \b
    | \b (?:the\s)? (?P<d>last|first) \s time \b""")


def read_payments(question: str) -> tuple[str, tuple[str, float] | None, str, int]:
    """What code reads by itself: an amount limit, and which single payments are asked for (a key of PICKS, or "") and
    how many. Returns the rest of the question for the model, which "last" or "over 400" would only confuse."""
    text, limit = question, None
    m = _LIMIT.search(text)
    if m:
        scale = {"k": 1_000, "t": 1_000, "l": 100_000, "c": 10_000_000}.get((m["unit"] or "-")[0].lower(), 1)
        limit = (_LIMIT_OPS.get(" ".join(m["word"].lower().split()), ">"),
                 round(float(m["amount"].replace(",", "")) * scale, 2))
        kept = (m["on"] or "") + m["noun"]
        if m["on"] and "bill" not in kept.lower():  # "spend on purchases" is all spending, "spend on bills" a category
            kept = ""
        text = text[:m.start()] + kept + text[m.end():]
    m = _PICK.search(text)
    if not m or re.search(r"(?i)\bhow (many|often)\b", text):
        return " ".join(text.split()), limit, "", 0
    pick = _PICK_WORDS[(m["a"] or m["b"] or m["c"] or m["d"]).lower()]
    n = int(m["n_a"] or m["n_b"] or m["n_c"] or (10 if m["many_a"] or m["many_b"] else 1))
    text = text[:m.start()] + (m["rest"] or m["noun"] or "") + text[m.end():]
    return " ".join(text.split()), limit, pick, n


# What a question can ask for that the form has no field for
_NO_FIELD = re.compile(r"""(?ix)
    # an amount limit on something other than single payments: months over 90,000
    \b (over|above|below|under|than|least|exceeding) \s (₹|rs\.?\s?|inr\s)? (?!20\d\d\b) \d
    | \b (hundred|thousand|lakhs?|crores?|million) \b
    | \b (second|third|2nd|3rd) \s (last|most|largest|biggest|highest|smallest|lowest|cheapest) \b
    # certain days, or a list by day or week (the day of the week is fine: that is group_by "weekday")
    | \b weekends? \b | \b (mon|tues|wednes|thurs|fri|satur|sun)days? \b
    | \b when \s (did|was|were|have) \b
    | \b (daily|weekly) \b | \b (per|a|each|every|which|what) \s (day|week)s? \b (?!\sof) | (?<!to.) \b dates? \b
    # moving money between your own accounts, which is not a payment
    | \b (own|other) \s accounts? \b
    # leaving something out
    | \b (excluding|except|other\sthan|apart\sfrom|not\s(counting|including)) \b
    # counting something other than transactions
    | \b how \s many \s (\w+\s)? (merchants|payees|people|places|shops|stores|categories|days|months) \b
""")
_LIST = re.compile(rf"(?i)\b(which|what|list|show) ((of|me|are|were|all|my) ){{0,3}}{_PAYMENT}s\b")  # not a total
_TIME_WORDS = re.compile(r"(?i)\b(20\d\d|fy|q[1-4]|jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec|this|last|past|"
                         r"previous|current|recent|latest|today|yesterday|now|since|ago|so far|till|until|to date|ytd)")
_LAST_WORDS = re.compile(r"(?i)\b(last|past|previous|recent|latest|since|ago)")


def without_invented_period(q: QuerySpec, said: str) -> QuerySpec:
    """Small models like to add "this year", or read "which 3 months" as the last 3. If the question mentions no
    time, the answer is about all of it."""
    last_n = re.fullmatch(r"last-\d+-(day|week|month)s?", q.period)
    if (q.period in PERIOD_WORDS or last_n) and not (_LAST_WORDS if last_n else _TIME_WORDS).search(said):
        return replace(q, period="all")
    return q


def with_named_categories(q: QuerySpec, question: str, cats: dict[str, Category]) -> QuerySpec:
    """Adds the categories that a question names and the model left out ("top 3 subscriptions"). Without them the
    answer would be about all spending."""
    about_spending = q.metric in ("spend", "money_out", "count", "average_payment") and q.also == "none"
    if q.categories or q.payees or not about_spending:
        return q
    named = dict.fromkeys(_category_named(word, cats) for word in re.findall(r"[A-Za-z]+", question))
    return replace(q, categories=[c for c in named if c and cats[c].kind in ("expense", "auto")])


def left_out(question: str, q: QuerySpec, today: date, data_min: date, data_max: date, fy_start: int = 4) -> bool:
    """Does the question ask for something that the filled-in form doesn't answer? Raises ValueError if the form
    has a period that code can't read."""
    compared = q.compare != "none" or "," in q.period
    if re.search(r"(?i)%|\bper ?cent|\b(share|proportion|fraction) of\b", question) and not compared and (
            "savings_rate" not in (q.metric, q.also) or q.categories or q.payees):
        return True
    if re.search(r"(?i)\b(lowest|least|smallest|cheapest|fewest)\b", question) and (
            q.top or q.group_by not in ("month", "year", "weekday")):
        return True  # lists start with the highest
    if re.search(r"(?i)\b(largest|biggest|highest|most|top)\b", question) and q.group_by == "none" and not compared:
        return True  # a single total has no highest

    # every number must be accounted for: part of the period, a payee's name or "top"
    known = {int(n) for n in re.findall(r"\d+", " ".join([q.period, *q.payees]))}
    if q.group_by != "none":  # "top" does nothing to a single total
        known.add(q.top)
    quarters = set()
    financial = re.search(r"(?i)\bfy|financial|fiscal", question)
    for _, p in form_periods(q, today, data_min, data_max, fy_start):
        for x in [p, p.prev(), p.last_year()] if q.compare != "none" else [p]:
            fy = x.start.year if x.start.month >= fy_start else x.start.year - 1
            known |= {x.start.day, x.end.day, x.start.month, x.end.month}
            known |= {n for y in (x.start.year, x.end.year, fy, fy + 1) for n in (y, y % 100)}
            if x.kind == "quarter":
                quarters.add(f"Q{(x.start.month - (fy_start if financial else 1)) % 12 // 3 + 1}")
    quarter = re.compile(r"(?i)\bq[1-4]\b")
    if {x.upper() for x in quarter.findall(question)} - quarters:
        return True
    numbers = [n.strip(",.").replace(",", "") for n in re.findall(r"\d[\d,.]*", quarter.sub(" ", question))]
    return any(not n.isdigit() or int(n) not in known for n in numbers)


# --------------------------------------------------------------------------- the model's part

_INTENT_SYSTEM = """You turn a question about the user's own bank transactions into a JSON query.
Fields:
- metric: "spend" = money spent on purchases and bills (use for spend / cost / pay / expenses),
  "income" = money received (salary, interest...), "savings" = income minus spend, "savings_rate" = % of income
  saved, "invested" = SIPs / stocks / FDs, "money_out" / "money_in" = every payment out / in,
  "count" = number of transactions, "average_payment", "balance" = account balance,
  "other" = the question needs something this form has no field for: an amount limit (over 500), the
  largest single payment, a percentage, particular dates or weekdays.
- also: a second metric if the question asks for two figures (how much and how many), else "none".
- period: {periods}; or a month like 2026-03, a quarter like 2026-Q1, a year like 2025, an Indian
  financial year like FY2025-26 or a quarter of one like FY2025-26-Q1, or dates like
  2026-01-05..2026-02-20. For two named periods to compare give both, like "2026-03,2026-07".
  Use "all" when the question mentions no time.
- compare: "previous_period", "same_period_last_year", or "none".
- group_by: "category" (breakdowns, where money went), "payee" (who, which merchants, top payees, X vs Y),
  "month" (per month, monthly trend), "year", "weekday", or "none".
- categories: only names from this list: {cats}. Food means "Food & Dining".
- payees: merchant or person names from the question in UPPER CASE, e.g. ["SWIGGY", "ZOMATO"]; else [].
- top: the number asked for ("top 5" -> 5), else 0.
Today is {today}."""


def _form(metric: str = "spend", period: str = "all", **fields) -> dict:
    return {"metric": metric, "also": "none", "period": period, "compare": "none", "group_by": "none",
            "categories": [], "payees": [], "top": 0, **fields}


# Worked examples for both prompts: the question, the form it should become, and the same thing in SQL.
_EXAMPLES: list[tuple[str, dict, str]] = [
    ("What did I spend on groceries in {example_month_label}?",
     _form(period="{example_month}", categories=["Groceries"]),
     "SELECT ROUND(SUM(spend)) AS total_spent FROM txns WHERE category = 'Groceries' AND month = '{example_month}'"),
    ("Where did my money go in {prev_year}?",
     _form(period="{prev_year}", group_by="category"),
     "SELECT category, ROUND(SUM(spend)) AS total_spent FROM txns WHERE year = {prev_year} GROUP BY category "
     "HAVING total_spent <> 0 ORDER BY total_spent DESC"),
    ("Compare this year's spending by category with last year",
     _form(period="ytd", compare="same_period_last_year", group_by="category"),
     "SELECT category, ROUND(SUM(CASE WHEN year = {year} THEN spend ELSE 0 END)) AS this_year, "
     "ROUND(SUM(CASE WHEN year = {prev_year} THEN spend ELSE 0 END)) AS last_year FROM txns GROUP BY category "
     "ORDER BY this_year DESC"),
    ("Netflix versus Spotify in {prev_year}",
     _form(period="{prev_year}", group_by="payee", payees=["NETFLIX", "SPOTIFY"]),
     "SELECT counterparty, ROUND(SUM(debit)) AS total_paid FROM txns WHERE (counterparty LIKE '%NETFLIX%' "
     "OR counterparty LIKE '%SPOTIFY%') AND year = {prev_year} GROUP BY counterparty ORDER BY total_paid DESC"),
    ("Savings rate per month this year",
     _form("savings_rate", "this-year", group_by="month"),
     "SELECT month, ROUND(100.0 * (SUM(income) - SUM(spend)) / SUM(income), 1) AS savings_rate FROM txns "
     "WHERE year = {year} GROUP BY month ORDER BY month"),
    ("Top 10 merchants last quarter",
     _form(period="last-quarter", group_by="payee", top=10),
     "SELECT counterparty, ROUND(SUM(spend)) AS total_spent FROM txns WHERE quarter = '{last_quarter}' "
     "GROUP BY counterparty ORDER BY total_spent DESC LIMIT 10"),
    ("Total salary received",
     _form("income", categories=["Salary"]),
     "SELECT ROUND(SUM(income)) AS total_salary FROM txns WHERE category = 'Salary'"),
    ("Is my transport spending this month higher than last month?",
     _form(period="this-month", compare="previous_period", categories=["Transport"]),
     "SELECT month, ROUND(SUM(spend)) AS total_spent FROM txns WHERE category = 'Transport' "
     "AND month IN ('{last_month}', '{this_month}') GROUP BY month ORDER BY month"),
    ("Fuel in Q2 {prev_year} versus Q1 {year}",
     _form(period="{prev_year}-Q2,{year}-Q1", categories=["Fuel"]),
     "SELECT quarter, ROUND(SUM(spend)) AS total_spent FROM txns WHERE category = 'Fuel' "
     "AND quarter IN ('{prev_year}-Q2', '{year}-Q1') GROUP BY quarter ORDER BY quarter"),
    ("What did I earn last quarter, and what was my savings rate?",
     _form("income", "last-quarter", also="savings_rate"),
     "SELECT ROUND(SUM(income)) AS income, ROUND(100.0 * (SUM(income) - SUM(spend)) / SUM(income), 1) AS savings_rate "
     "FROM txns WHERE quarter = '{last_quarter}'"),
    ("Which of my payments were above 20,000?",
     _form("other"),
     "SELECT date, counterparty, ROUND(debit) AS paid FROM txns WHERE debit > 20000 ORDER BY date"),
    ("What percent of my payments this year were by card?",
     _form("other", "this-year"),
     "SELECT ROUND(100.0 * SUM(CASE WHEN channel = 'CARD' THEN 1 ELSE 0 END) / COUNT(*), 1) AS card_pct FROM txns "
     "WHERE debit > 0 AND year = {year}"),
]

_SQL_SYSTEM = """You write SQLite queries for a personal-finance database (amounts in Indian rupees).

Table txns has one row per bank transaction:
  id TEXT, date TEXT 'YYYY-MM-DD', year INTEGER, month TEXT 'YYYY-MM', quarter TEXT 'YYYY-Qn',
  fy TEXT Indian financial year April-March (this one is '{fy}', the last one '{last_fy}'), weekday TEXT 'Mon'..'Sun',
  account TEXT, counterparty TEXT (payee or payer name in UPPER CASE), narration TEXT (raw bank text),
  channel TEXT (UPI, CARD, ATM, NEFT, IMPS, NACH, INTEREST, ...), category TEXT, kind TEXT,
  debit REAL (money out, >= 0; the size of a payment), credit REAL (money in, >= 0),
  spend REAL (spending; 0 unless kind = 'expense'), income REAL (0 unless kind = 'income'),
  invest REAL (money invested; 0 unless kind = 'investment'), balance REAL (balance after the transaction)

kind is 'income', 'expense', 'investment' or 'transfer' (moves between own accounts - never count these).
Categories: {cats}

Rules:
- Spending = SUM(spend). Income = SUM(income). Savings = SUM(income) - SUM(spend). Invested = SUM(invest).
- Always put OR conditions in parentheses before adding AND: WHERE (a OR b) AND year = 2026.
- A calendar month is month = 'YYYY-MM' and a year is year = YYYY. Q1 of a financial year is April to June.
- Filter by time only if the question mentions a time.
- Use ROUND() on money. Column aliases must be single words like total_spent (no spaces).
- Today is {today}. Data covers {data_min} to {data_max}.
Reply with ONE SQLite SELECT statement inside a ```sql code block and nothing else."""

_TIME_ONLY = {*an._MONTHS, *("and what how about same also now then but in for during the of a whole this last past "
                             "previous current day week month quarter year financial fy all time so far").split()}
_FOLLOW_UP = re.compile(r"(?i)^(and|what about|how about|same|also|now|vs\.?|versus|compared?|then|but|only|"
                        r"just|excluding|without)\b")


_SMALL_WORDS = set("with on to at from i my did pay paid buy bought order orders payment payments".split())


def _besides_time(question: str) -> set[str]:
    """The words of a follow-up that aren't about a time: "and in September?" has none."""
    return {w for w in re.findall(r"\w+", question.lower())
            if w not in _TIME_ONLY and not re.fullmatch(r"\d+|q[1-4]|fy\d+", w)}


@dataclass
class Answer:
    question: str
    sql: str
    result: pd.DataFrame
    text: str
    attempts: int
    mode: str = "structured"  # structured | sql
    spec: QuerySpec | None = None


@dataclass
class Asker:
    client: Ollama
    edf: pd.DataFrame
    cats: dict[str, Category]
    today: date
    fy_start: int = 4
    history: list[tuple[str, QuerySpec | None, str]] = field(default_factory=list)  # question, form if used, SQL

    def __post_init__(self):
        self.conn = build_db(self.edf)
        self.data_min = date.fromisoformat(self.edf["date"].min())
        self.data_max = date.fromisoformat(self.edf["date"].max())
        ex = date(self.today.year - 1, 8, 1)
        self.ctx = {
            "today": self.today.isoformat(), "year": self.today.year, "prev_year": self.today.year - 1,
            "fy": fy_label(self.today, self.fy_start), "example_month": f"{ex:%Y-%m}",
            "example_month_label": f"{ex:%B %Y}", "data_min": self.edf["date"].min(),
            "data_max": self.edf["date"].max(), "cats": ", ".join(f'"{c}"' for c in self.cats),
            "periods": ", ".join(PERIOD_WORDS), "this_month": f"{self.today:%Y-%m}",
            "last_fy": fy_label(self.today.replace(year=self.today.year - 1, day=1), self.fy_start),
        }
        last_month = an.parse_period("last-month", self.today).start
        last_quarter = an.parse_period("last-quarter", self.today).start
        self.ctx["last_month"] = f"{last_month:%Y-%m}"
        self.ctx["last_quarter"] = f"{last_quarter.year}-Q{(last_quarter.month - 1) // 3 + 1}"

    def _fill(self, obj):
        if isinstance(obj, str):
            return obj.format(**self.ctx)
        if isinstance(obj, list):
            return [self._fill(x) for x in obj]
        if isinstance(obj, dict):
            return {k: self._fill(v) for k, v in obj.items()}
        return obj

    def _is_follow_up(self, question: str) -> bool:
        if not self.history:
            return False
        if _FOLLOW_UP.match(question.strip()) or not _besides_time(question):
            return True
        last = self.history[-1][1]  # after "orders over 400" or a free-form answer, "Top 5 payees" is a new question
        return len(question.split()) <= 4 and last is not None and not (last.limit or last.pick)

    def parse(self, question: str, follow_up: bool = False) -> QuerySpec:
        schema = {
            "type": "object",
            "properties": {
                "metric": {"type": "string", "enum": list(METRICS) + ["balance", "other"]},
                "also": {"type": "string", "enum": ["none", *METRICS]},
                "period": {"type": "string"},
                "compare": {"type": "string", "enum": ["none", *COMPARE]},
                "group_by": {"type": "string", "enum": ["none", *GROUPS]},
                "categories": {"type": "array", "items": {"type": "string", "enum": list(self.cats)}},
                "payees": {"type": "array", "items": {"type": "string"}},
                "top": {"type": "integer"},
            },
            "required": ["metric", "also", "period", "compare", "group_by", "categories", "payees", "top"],
        }
        msgs = [{"role": "system", "content": _INTENT_SYSTEM.format(**self.ctx)}]
        for q, form, _ in _EXAMPLES:
            msgs += [{"role": "user", "content": self._fill(q)},
                     {"role": "assistant", "content": json.dumps(self._fill(form))}]
        if follow_up:
            q, spec, _ = self.history[-1]
            msgs += [{"role": "user", "content": read_payments(q)[0]},
                     {"role": "assistant", "content": spec.for_model()}]
        msgs.append({"role": "user", "content": question})
        text = self.client.chat(msgs, schema=schema, max_tokens=200)
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise LLMError(f"The model returned invalid JSON: {text[:120]}") from exc
        return QuerySpec.from_json(data, self.cats)

    def _payments(self, q: QuerySpec, text: str, limit: tuple[str, float] | None, pick: str,
                  n: int) -> QuerySpec | None:
        """The form for "orders over 400" or "my largest payment", which are about money that went out: None for "my
        last salary payment". Nor can a form say "the largest payment of each month" or "my largest payment by card"."""
        if {q.metric, q.also} & {"income", "money_in", "savings", "savings_rate", "balance"} or any(
                self.cats[c].kind in ("income", "transfer") for c in q.categories):
            return None
        if not pick:
            return replace(q, limit=limit)
        if q.also != "none" or q.compare != "none" or "," in q.period or re.search(
                r"(?i)\b(each|every|per|by|monthly|yearly)\b", text):
            return None
        return replace(q, metric="spend", group_by="none", top=n, limit=limit, pick=pick)

    def _same_question(self, last: QuerySpec, q: QuerySpec, text: str) -> QuerySpec:
        """"and in September?" is the last question about another month, and after "my last order", "and from Zomato?"
        is the same about another payee. The model tends to drop the rest of the question, so code keeps it."""
        said = _besides_time(text)
        if not said:
            return replace(last, period=q.period)
        if not (last.limit or last.pick):
            return q
        payees = [p for p in q.payees if p.lower() in text.lower()]
        named = {w: c for w in said if (c := _category_named(w, self.cats))}
        if said - set(" ".join(payees).lower().split()) - set(named) - _SMALL_WORDS:
            return replace(q, limit=last.limit)  # "and how much did they cost?"
        return replace(last, payees=payees, categories=list(dict.fromkeys(named.values())),
                       period=q.period if _TIME_WORDS.search(text) else last.period)

    def ask(self, question: str, phrase: bool = True) -> Answer:
        follow_up = self._is_follow_up(question)
        last = self.history[-1][1] if follow_up else None
        text, limit, pick, n = read_payments(question)
        if (follow_up and last is None) or _NO_FIELD.search(text) or (not pick and _LIST.search(text)):
            return self.ask_sql(question, phrase)
        spec: QuerySpec | None = self.parse(text, follow_up)
        if limit or pick:
            spec = self._payments(spec, text, limit, pick, n)
        elif last is not None:
            spec = self._same_question(last, spec, text)
        if spec is None:
            return self.ask_sql(question, phrase)
        spec = with_named_categories(spec, text, self.cats)
        spec = without_invented_period(spec, f"{self.history[-1][0]} {text}" if follow_up else text)
        span = (self.today, self.data_min, self.data_max, self.fy_start)
        try:
            fits = spec.metric != "other" and not left_out(text, spec, *span)
        except ValueError:  # a period that code can't read
            fits = False
        if not fits:
            return self.ask_sql(question, phrase)
        res = run_structured(self.conn, spec, *span)
        self.history.append((question, spec, res.sql))
        return Answer(question, res.sql, res.table, res.text, 1, "structured", spec)

    # ------------------------------------------------------------- free-form fallback
    def _sql_messages(self, question: str) -> list[dict]:
        msgs = [{"role": "system", "content": _SQL_SYSTEM.format(**self.ctx)}]
        for q, _, sql in _EXAMPLES:
            msgs += [{"role": "user", "content": self._fill(q)},
                     {"role": "assistant", "content": f"```sql\n{self._fill(sql)}\n```"}]
        if self._is_follow_up(question) and self.history[-1][2]:
            q, _, sql = self.history[-1]
            msgs += [{"role": "user", "content": q},
                     {"role": "assistant", "content": f"```sql\n{sql.split(';')[0]}\n```"}]
        return [*msgs, {"role": "user", "content": question}]

    def ask_sql(self, question: str, phrase: bool = True) -> Answer:
        msgs = self._sql_messages(question)
        error, result, sql = "", None, ""
        for attempt in range(1, 4):
            # a retry at temperature 0 would just replay the same mistake
            reply = self.client.chat(msgs, temperature=0.0 if attempt == 1 else 0.4, max_tokens=400)
            try:
                sql = extract_sql(reply)
                result = run_sql(self.conn, sql)
            except (sqlite3.Error, ValueError, LLMError) as exc:
                error, result = str(exc), None
                feedback = f"That query failed: {error}. Reply with a corrected SQLite SELECT in a ```sql block."
            else:
                if not _empty(result) or attempt == 3:
                    break
                feedback = ("That query returned no data. Re-check the filters (month = 'YYYY-MM', year = YYYY, "
                            "OR conditions in parentheses, names matched with LIKE) and reply with a corrected "
                            "query in a ```sql block.")
            msgs += [{"role": "assistant", "content": reply}, {"role": "user", "content": feedback}]
        if result is None:
            raise LLMError(f"Could not build a working query ({error}). Try rephrasing the question.")
        self.history.append((question, None, sql))
        text = self.phrase(result) if phrase else ""
        return Answer(question, sql, result, text, attempt, "sql")

    def phrase(self, result: pd.DataFrame) -> str:
        if _empty(result):
            return (f"No matching transactions. Your data covers {fmt_date(self.data_min)} to "
                    f"{fmt_date(self.data_max)}; try different words for the payee or period.")
        return in_words(result)
