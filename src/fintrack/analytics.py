"""The numbers behind reports: periods, totals, trends, recurring payments and insights.

Money is split by *kind* so the headline numbers mean something:
  income      salary, interest, dividends... (refund-style debits net against it)
  expense     real spending (refunds credited to an expense category reduce it)
  investment  SIPs, stocks, FD - savings, not spending
  transfer    moves between your own accounts - ignored
"""

from __future__ import annotations

import calendar
import re
from dataclasses import dataclass
from datetime import date, timedelta

import numpy as np
import pandas as pd

from .categorize import PEOPLE, SELF_TRANSFER, UNCATEGORIZED, Category
from .narration import display_name
from .util import fmt_date, fmt_inr, fy_label, is_card, read_csv_str

# --------------------------------------------------------------------------- periods

_MONTHS = {m.lower(): i for i, m in enumerate(calendar.month_abbr) if m}
_MONTHS.update({m.lower(): i for i, m in enumerate(calendar.month_name) if m})


@dataclass(frozen=True)
class Period:
    start: date
    end: date
    kind: str  # month | quarter | year | fy | custom
    label: str
    short: str

    @property
    def days(self) -> int:
        return (self.end - self.start).days + 1

    def prev(self) -> "Period":
        if self.kind == "month":
            last = self.start - timedelta(days=1)
            return month_period(last.year, last.month)
        if self.kind == "quarter":
            last = self.start - timedelta(days=1)
            return quarter_period(last.year, (last.month - 1) // 3 + 1)
        if self.kind == "year":
            return year_period(self.start.year - 1)
        if self.kind == "fy":
            return fy_period(self.start.year - 1, self.start.month)
        span = self.end - self.start
        end = self.start - timedelta(days=1)
        return custom_period(end - span, end)

    def last_year(self) -> "Period":
        if self.kind == "month":
            return month_period(self.start.year - 1, self.start.month)
        if self.kind == "quarter":
            return quarter_period(self.start.year - 1, (self.start.month - 1) // 3 + 1)
        if self.kind in ("year", "fy"):
            return self.prev()
        return custom_period(_minus_year(self.start), _minus_year(self.end))


def _minus_year(d: date) -> date:
    try:
        return d.replace(year=d.year - 1)
    except ValueError:  # 29 Feb
        return d.replace(year=d.year - 1, day=28)


def month_period(y: int, m: int) -> Period:
    end = date(y, m, calendar.monthrange(y, m)[1])
    return Period(date(y, m, 1), end, "month", f"{calendar.month_name[m]} {y}", f"{calendar.month_abbr[m]} {y}")


def quarter_period(y: int, q: int) -> Period:
    m1 = 3 * (q - 1) + 1
    end_m = m1 + 2
    end = date(y, end_m, calendar.monthrange(y, end_m)[1])
    label = f"{calendar.month_abbr[m1]}–{calendar.month_abbr[end_m]} {y}"
    return Period(date(y, m1, 1), end, "quarter", label, f"Q{q} {y}")


def year_period(y: int) -> Period:
    return Period(date(y, 1, 1), date(y, 12, 31), "year", str(y), str(y))


def fy_period(start_year: int, fy_start: int = 4) -> Period:
    start = date(start_year, fy_start, 1)
    end_y, end_m = (start_year + 1, fy_start - 1) if fy_start > 1 else (start_year, 12)
    end = date(end_y, end_m, calendar.monthrange(end_y, end_m)[1])
    label = fy_label(start, fy_start).replace("FY", "FY ")
    return Period(start, end, "fy", label, label)


def custom_period(start: date, end: date) -> Period:
    if start.year == end.year:
        label = f"{start.day} {start:%b} – {end.day} {end:%b %Y}"
    else:
        label = f"{fmt_date(start)} – {fmt_date(end)}"
    return Period(start, end, "custom", label, label)


def day_period(d: date) -> Period:
    return Period(d, d, "custom", fmt_date(d), fmt_date(d))


def parse_period(spec: str, today: date, fy_start: int = 4) -> Period:
    s = spec.strip().lower().replace("_", "-").replace(" ", "-")
    fy_start_year = today.year if today.month >= fy_start else today.year - 1
    q_now = (today.month - 1) // 3 + 1
    monday = today - timedelta(days=today.weekday())
    rel = {
        "today": lambda: day_period(today),
        "yesterday": lambda: day_period(today - timedelta(days=1)),
        "this-week": lambda: custom_period(monday, monday + timedelta(days=6)),
        "last-week": lambda: custom_period(monday - timedelta(days=7), monday - timedelta(days=1)),
        "this-month": lambda: month_period(today.year, today.month),
        "last-month": lambda: month_period(*((today.year, today.month - 1) if today.month > 1 else (today.year - 1, 12))),
        "this-quarter": lambda: quarter_period(today.year, q_now),
        "last-quarter": lambda: quarter_period(today.year, q_now).prev(),
        "this-year": lambda: year_period(today.year),
        "last-year": lambda: year_period(today.year - 1),
        "ytd": lambda: year_period(today.year),
        "this-fy": lambda: fy_period(fy_start_year, fy_start),
        "fytd": lambda: fy_period(fy_start_year, fy_start),
        "last-fy": lambda: fy_period(fy_start_year - 1, fy_start),
        "last-12-months": lambda: custom_period(_minus_year(today) + timedelta(days=1), today),
        "12m": lambda: custom_period(_minus_year(today) + timedelta(days=1), today),
    }
    if s in rel:
        return rel[s]()
    if m := re.fullmatch(r"(\d{4})-(\d{1,2})", s):
        return month_period(int(m[1]), int(m[2]))
    if m := re.fullmatch(r"([a-z]+)-(\d{4})", s):
        if m[1] in _MONTHS:
            return month_period(int(m[2]), _MONTHS[m[1]])
    if m := re.fullmatch(r"(\d{4})-?q([1-4])|q([1-4])-?(\d{4})", s):
        y, q = (m[1], m[2]) if m[1] else (m[4], m[3])
        return quarter_period(int(y), int(q))
    if m := re.fullmatch(r"(\d{4})", s):
        return year_period(int(m[1]))
    if m := re.fullmatch(r"fy-?(\d{4})-(\d{2})", s):
        return fy_period(int(m[1]), fy_start)
    if m := re.fullmatch(r"fy-?(\d{2}|\d{4})", s):
        end_year = int(m[1]) + (2000 if len(m[1]) == 2 else 0)
        return fy_period(end_year - 1, fy_start)
    if m := re.fullmatch(r"(fy.+?)-?q([1-4])|q([1-4])-?(?:of-)?(fy.+)", s):  # a quarter of a financial year
        fy, q = parse_period(m[1] or m[4], today, fy_start), int(m[2] or m[3])
        first = fy.start.month + 3 * (q - 1)
        start = date(fy.start.year + (first - 1) // 12, (first - 1) % 12 + 1, 1)
        end_y, end_m = (start.year, start.month + 2) if start.month <= 10 else (start.year + 1, start.month - 10)
        end = date(end_y, end_m, calendar.monthrange(end_y, end_m)[1])
        return Period(start, end, "quarter" if start.month % 3 == 1 else "custom", f"Q{q} {fy.label}", f"Q{q} {fy.label}")
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        return day_period(date.fromisoformat(s))
    if m := re.fullmatch(r"(?:last|past)-(\d{1,3})-(day|week)s?", s):
        days = int(m[1]) * (7 if m[2] == "week" else 1)
        return custom_period(today - timedelta(days=max(days, 1) - 1), today)
    if m := re.fullmatch(r"(.+?)-?(?:\.\.|/|:|-to-)-?(.+)", s):  # from the start of one to the end of the other
        start, end = parse_period(m[1], today, fy_start).start, parse_period(m[2], today, fy_start).end
        if start <= end:
            return custom_period(start, end)
    raise ValueError(
        f"Unknown period '{spec}'. Try 2026-10, oct-2026, 2026-Q3, 2026, FY2025-26, FY2025-26-Q1, last-month, ytd, "
        "fytd, last-12-months or 2026-01-01..2026-03-31."
    )


# --------------------------------------------------------------------------- enrichment

def enrich(df: pd.DataFrame, cats: dict[str, Category], fy_start: int = 4) -> pd.DataFrame:
    """Add amount, kind, spend/income/invest and calendar columns used everywhere else."""
    out = df.copy()
    out["amount"] = (out["credit"] - out["debit"]).round(2)
    kind_of = {c.name: c.kind for c in cats.values()}
    kind = out["category"].map(kind_of).fillna("auto").astype(str)
    kind = pd.Series(np.where(kind == "auto", np.where(out["amount"] >= 0, "income", "expense"), kind),
                     index=out.index, dtype=str)
    out["kind"] = kind
    out["spend"] = np.where(kind == "expense", -out["amount"], 0.0)
    out["income"] = np.where(kind == "income", out["amount"], 0.0)
    out["invest"] = np.where(kind == "investment", -out["amount"], 0.0)
    dt = pd.to_datetime(out["date"], format="%Y-%m-%d")
    out["dt"] = dt
    out["year"] = dt.dt.year.astype("int64")
    out["month"] = dt.dt.strftime("%Y-%m")
    out["quarter"] = dt.dt.year.astype(str) + "-Q" + dt.dt.quarter.astype(str)
    fy_year = np.where(dt.dt.month >= fy_start, dt.dt.year, dt.dt.year - 1)
    out["fy"] = [f"FY{y}-{(y + 1) % 100:02d}" for y in fy_year]
    out["weekday"] = dt.dt.strftime("%a")
    return out


def rows_between(edf: pd.DataFrame, start: date, end: date) -> pd.DataFrame:
    s, e = start.isoformat(), end.isoformat()
    return edf[(edf["date"] >= s) & (edf["date"] <= e)]


# --------------------------------------------------------------------------- summaries

@dataclass
class Summary:
    start: date
    end: date
    rows: pd.DataFrame
    income: float
    spend: float
    invest: float
    money_in: float
    money_out: float
    by_category: pd.Series
    income_by_category: pd.Series

    @property
    def net(self) -> float:
        return self.income - self.spend

    @property
    def rate(self) -> float | None:
        return self.net / self.income if self.income > 0 else None

    @property
    def n(self) -> int:
        return len(self.rows)


def summarize(edf: pd.DataFrame, start: date, end: date) -> Summary:
    rows = rows_between(edf, start, end)
    exp = rows[rows["kind"] == "expense"].groupby("category")["spend"].sum().round(2)
    inc = rows[rows["kind"] == "income"].groupby("category")["income"].sum().round(2)
    return Summary(
        start=start, end=end, rows=rows,
        income=round(float(rows["income"].sum()), 2),
        spend=round(float(rows["spend"].sum()), 2),
        invest=round(float(rows["invest"].sum()), 2),
        money_in=round(float(rows["credit"].sum()), 2),
        money_out=round(float(rows["debit"].sum()), 2),
        by_category=exp[exp != 0].sort_values(ascending=False),
        income_by_category=inc[inc != 0].sort_values(ascending=False),
    )


@dataclass
class Comparison:
    """A report period plus like-for-like comparison windows (same day-span)."""
    period: Period
    start: date  # effective start (clipped to data)
    end: date
    partial: bool
    cur: Summary
    prev: Summary | None
    prev_label: str
    ly: Summary | None
    ly_label: str


def matching_window(p: Period, start: date, end: date, earlier: Period) -> tuple[date, date]:
    """The part of an earlier period to compare with start..end of p: the same days if p is still running, and
    everything up to its end if p is finished (all 31 days of August for a full September)."""
    s = earlier.start + timedelta(days=(start - p.start).days)
    e = earlier.end if end == p.end else min(earlier.start + timedelta(days=(end - p.start).days), earlier.end)
    return s, e


def compare(edf: pd.DataFrame, period: Period, data_start: date, data_end: date) -> Comparison:
    start, end = max(period.start, data_start), min(period.end, data_end)
    partial = (start, end) != (period.start, period.end)
    cur = summarize(edf, start, end)

    def maybe(p: Period) -> tuple[Summary | None, str]:
        s, e = matching_window(period, start, end, p)
        if s > e or s < data_start or e > data_end:
            return None, p.short
        if not partial:
            label = p.short
        elif (s.year, s.month) == (e.year, e.month):
            label = f"{s.day}–{e.day} {e:%b %Y}"
        else:
            label = f"{fmt_date(s)} – {fmt_date(e)}"
        return summarize(edf, s, e), label

    prev, prev_label = maybe(period.prev())
    if period.kind in ("year", "fy"):
        ly, ly_label = None, ""
    else:
        ly, ly_label = maybe(period.last_year())
    return Comparison(period, start, end, partial, cur, prev, prev_label, ly, ly_label)


def change(cur: float, prev: float | None) -> float | None:
    if prev is None or abs(prev) < 1:
        return None
    return (cur - prev) / abs(prev)


# --------------------------------------------------------------------------- series

def last_day(edf: pd.DataFrame) -> date:
    """Where your data ends. A credit card's month runs into the next one, so the bank accounts decide, if there are any."""
    bank = edf[~edf["account"].map(is_card)]
    return date.fromisoformat((edf if bank.empty else bank)["date"].max())


def monthly(edf: pd.DataFrame, end: date, months: int = 12, data_start: date | None = None) -> pd.DataFrame:
    end_m = date(end.year, end.month, 1)
    starts = []
    y, m = end_m.year, end_m.month
    for _ in range(months):
        starts.append(date(y, m, 1))
        y, m = (y, m - 1) if m > 1 else (y - 1, 12)
    starts.reverse()
    if data_start is not None:
        first = date(data_start.year, data_start.month, 1)
        starts = [s for s in starts if s >= first]
    keys = [s.strftime("%Y-%m") for s in starts]
    g = edf[edf["month"].isin(keys)].groupby("month")[["income", "spend", "invest"]].sum()
    out = pd.DataFrame({"month": keys, "start": starts})
    out = out.merge(g, left_on="month", right_index=True, how="left").fillna(
        {"income": 0.0, "spend": 0.0, "invest": 0.0})
    out["net"] = out["income"] - out["spend"]
    return out


def account_balances(edf: pd.DataFrame, start: date, end: date) -> pd.DataFrame:
    """What each account held just before `start` (opening) and at the end of `end` (closing). For an account whose
    statements begin later than `start`, opening is what it held before its first transaction."""
    rows = edf[edf["balance"].notna() & (edf["date"] <= end.isoformat())].sort_values(["date", "day_seq"], kind="stable")
    first = rows.drop_duplicates("account").set_index("account")
    before = rows[rows["date"] < start.isoformat()].drop_duplicates("account", keep="last").set_index("account")
    closing = rows.drop_duplicates("account", keep="last").set_index("account")["balance"]
    opening = before["balance"].reindex(first.index).fillna(first["balance"] - first["amount"])
    return pd.DataFrame({"opening": opening, "closing": closing})


def balance_series(edf: pd.DataFrame, start: date, end: date) -> pd.DataFrame:
    """End-of-day balance per account, summed across accounts. An account counts from its first statement on, also on
    days and in periods without a transaction."""
    rows = rows_between(edf, start, end)
    rows = rows[rows["balance"].notna()]
    if rows.empty:
        return pd.DataFrame(columns=["date", "balance"])
    last = rows.sort_values(["date", "day_seq"]).groupby(["account", "date"]).tail(1)
    wide = last.pivot(index="date", columns="account", values="balance").sort_index().ffill()
    earlier = edf[edf["date"] < start.isoformat()]
    held = account_balances(earlier, start, start)["closing"]
    wide = wide.reindex(columns=wide.columns.union(held.index)).fillna(held)
    total = wide.sum(axis=1, min_count=1).dropna()
    return pd.DataFrame({"date": pd.to_datetime(total.index), "balance": total.values})


def top_counterparties(rows: pd.DataFrame, n: int = 10) -> pd.DataFrame:
    exp = rows[(rows["kind"] == "expense") & (rows["spend"] > 0)]
    if exp.empty:
        return pd.DataFrame(columns=["name", "category", "count", "amount"])
    g = exp.groupby("counterparty_key", sort=False).agg(
        name=("counterparty", lambda s: s.mode().iat[0]),
        category=("category", lambda s: s.mode().iat[0]),
        count=("txn_id", "count"),
        amount=("spend", "sum"),
    )
    return g.sort_values("amount", ascending=False).head(n).reset_index(drop=True)


def largest(rows: pd.DataFrame, n: int = 8, exclude_keys: set[str] | None = None) -> pd.DataFrame:
    """Biggest payments, one per payee, optionally skipping recurring payees (rent, SIP...)."""
    out = rows[(rows["debit"] > 0) & (rows["kind"] != "transfer")]
    if exclude_keys:
        out = out[~out["counterparty_key"].isin(exclude_keys)]
    out = out.sort_values("debit", ascending=False)
    ident = out["counterparty_key"].where(out["counterparty_key"] != "", out["txn_id"])
    return out[~ident.duplicated()].head(n)


# --------------------------------------------------------------------------- recurring

_CADENCES = [("weekly", 6, 8, 52), ("monthly", 26, 35, 12), ("quarterly", 84, 98, 4), ("yearly", 350, 380, 1)]
_NOT_RECURRING = {"Cash Withdrawal", SELF_TRANSFER, "Fees & Charges", UNCATEGORIZED}


def recurring(edf: pd.DataFrame, as_of: date, lookback_days: int = 400) -> pd.DataFrame:
    """Subscriptions, rent, SIPs, EMIs...: same payee, similar amount, regular rhythm."""
    since = (as_of - timedelta(days=lookback_days)).isoformat()
    d = edf[(edf["debit"] > 0) & (edf["date"] >= since) & (edf["date"] <= as_of.isoformat())
            & (edf["counterparty_key"] != "") & ~edf["category"].isin(_NOT_RECURRING)]
    found = []
    for key, g in d.groupby("counterparty_key", sort=False):
        if len(g) < 3:
            continue
        g = g.sort_values("date")
        days = np.array([date.fromisoformat(x).toordinal() for x in g["date"]])
        gaps = np.diff(days)
        if len(gaps) < 2:
            continue
        med = float(np.median(gaps))
        cadence = next(((name, per) for name, lo, hi, per in _CADENCES if lo <= med <= hi), None)
        if cadence is None or np.mean(np.abs(gaps - med) <= max(3.0, 0.2 * med)) < 0.6:
            continue
        amounts = g["debit"].to_numpy()
        typical = float(np.median(amounts))
        spread = float(np.median(np.abs(amounts - typical))) / typical if typical else 1.0
        if spread > 0.35:
            continue
        first, last = date.fromordinal(int(days[0])), date.fromordinal(int(days[-1]))
        found.append({
            "key": key,
            "name": g["counterparty"].iat[-1],
            "category": g["category"].iat[-1],
            "cadence": cadence[0],
            "amount": typical,
            "annual": typical * cadence[1],
            "count": len(g),
            "first": first,
            "last": last,
            "next_due": last + timedelta(days=round(med)),
            "active": (as_of - last).days <= med * 1.5 + 3,
            "is_new": first >= as_of - timedelta(days=med * 3.5),
            "variable": spread > 0.05,
        })
    cols = ["key", "name", "category", "cadence", "amount", "annual", "count", "first", "last",
            "next_due", "active", "is_new", "variable"]
    if not found:
        return pd.DataFrame(columns=cols)
    return pd.DataFrame(found, columns=cols).sort_values(["active", "annual"], ascending=[False, False])


# --------------------------------------------------------------------------- budgets & tax

def load_budgets(path) -> dict[str, float]:
    if not path.exists():
        return {}
    out = {}
    for r in read_csv_str(path).to_dict("records"):
        try:
            out[str(r.get("category", "")).strip()] = float(r.get("monthly_budget", ""))
        except (TypeError, ValueError):
            continue
    return {k: v for k, v in out.items() if k and v > 0}


def months_equivalent(start: date, end: date) -> float:
    total, cur = 0.0, date(start.year, start.month, 1)
    while cur <= end:
        dim = calendar.monthrange(cur.year, cur.month)[1]
        m_end = date(cur.year, cur.month, dim)
        overlap = (min(end, m_end) - max(start, cur)).days + 1
        total += max(0, overlap) / dim
        cur = m_end + timedelta(days=1)
    return total


def budget_table(s: Summary, budgets: dict[str, float]) -> pd.DataFrame:
    if not budgets:
        return pd.DataFrame(columns=["category", "spent", "budget", "used"])
    k = months_equivalent(s.start, s.end)
    rows = [{"category": c, "spent": float(s.by_category.get(c, 0.0)), "budget": b * k} for c, b in budgets.items()]
    out = pd.DataFrame(rows)
    out["used"] = out["spent"] / out["budget"]
    return out.sort_values("used", ascending=False)


def tax_summary(rows: pd.DataFrame) -> list[tuple[str, float, str]]:
    def cat_sum(name, col):
        return float(rows.loc[rows["category"] == name, col].sum())

    items = [
        ("Interest earned", cat_sum("Interest", "income"), "Taxable: report under 'Income from other sources'"),
        ("Dividends", cat_sum("Dividends", "income"), "Taxable at your slab rate"),
        ("Invested", float(rows["invest"].sum()), "ELSS / PPF / NPS portions may qualify for 80C / 80CCD (old regime)"),
        ("Insurance premiums", cat_sum("Insurance", "spend"), "Life: 80C, health: 80D (old regime)"),
        ("Donations & gifts", cat_sum("Gifts & Donations", "spend"), "Eligible donations: 80G (keep receipts)"),
        ("Rent & home", cat_sum("Rent & Home", "spend"), "Rent part may support an HRA / 80GG claim (old regime)"),
        ("Taxes paid", cat_sum("Taxes", "spend"), "Advance / self-assessment tax paid from this account"),
    ]
    return [i for i in items if abs(i[1]) >= 1]


# --------------------------------------------------------------------------- insights

def insights(cmp: Comparison, edf: pd.DataFrame, rec: pd.DataFrame, budgets: pd.DataFrame,
             spike_ratio: float = 1.5, spike_min: float = 1000.0) -> list[str]:
    """Plain-English observations, most useful first. All numbers come from the data."""
    out: list[str] = []
    cur, prev, ly = cmp.cur, cmp.prev, cmp.ly
    if cur.n == 0:
        return ["No transactions in this period."]

    if prev is not None and prev.spend > 0:
        ch = change(cur.spend, prev.spend)
        if ch is not None:
            word = "more" if ch > 0 else "less"
            out.append(f"You spent {fmt_inr(cur.spend)}, {abs(ch) * 100:.0f}% {word} than {cmp.prev_label} "
                       f"({fmt_inr(prev.spend)}).")
    else:
        out.append(f"You spent {fmt_inr(cur.spend)} across {cur.n} transactions.")

    if cur.income > 0:
        if cur.net >= 0:
            out.append(f"You kept {cur.rate * 100:.0f}% of what came in ({fmt_inr(cur.net)} of {fmt_inr(cur.income)}).")
        else:
            out.append(f"Spending exceeded income by {fmt_inr(-cur.net)} – the gap came out of savings.")
    if cur.invest > 0:
        out.append(f"{fmt_inr(cur.invest)} went into investments.")

    n_months = months_equivalent(cmp.start, cmp.end)
    if n_months >= 2.5:
        out.append(f"An average month: {fmt_inr(cur.spend / n_months)} spent, {fmt_inr(cur.net / n_months)} saved.")
        exp = cur.rows[cur.rows["kind"] == "expense"]
        per_month = exp.groupby("month")["spend"].sum()
        if len(per_month) >= 2:
            top_m = per_month.idxmax()
            label = date.fromisoformat(top_m + "-01").strftime("%b %Y")
            line = f"Costliest month: {label} at {fmt_inr(per_month.max())}"
            big = exp[exp["month"] == top_m].nlargest(1, "spend")
            if not big.empty and big["spend"].iat[0] >= 0.25 * per_month.max():
                b = big.iloc[0]
                line += f", including {display_name(b['counterparty'] or b['category'])} ({fmt_inr(b['spend'])})"
            out.append(line + ".")

    if not cur.by_category.empty:
        top, amt = cur.by_category.index[0], cur.by_category.iat[0]
        if cur.spend > 0 and top != UNCATEGORIZED:
            out.append(f"Biggest category: {top} at {fmt_inr(amt)} ({amt / cur.spend * 100:.0f}% of spending).")

    # spikes vs the average of the previous three like-for-like windows
    data_start = date.fromisoformat(edf["date"].min())
    history = []
    p = cmp.period
    for _ in range(3):
        p = p.prev()
        ws, we = matching_window(cmp.period, cmp.start, cmp.end, p)
        if ws < data_start:
            break
        history.append(summarize(edf, ws, we).by_category)
    if len(history) == 3:
        avg = pd.concat(history, axis=1).fillna(0).mean(axis=1)
        spikes = []
        for cat, amt in cur.by_category.items():
            base = float(avg.get(cat, 0.0))
            if cat in (UNCATEGORIZED, PEOPLE):
                continue
            if amt >= spike_min + base and (base == 0 or amt >= spike_ratio * base):
                spikes.append((amt - base, cat, amt, base))
        for _, cat, amt, base in sorted(spikes, reverse=True)[:2]:
            if base > 0:
                out.append(f"{cat} jumped to {fmt_inr(amt)} – {amt / base:.1f}× its recent average "
                           f"({fmt_inr(base)}).")
            else:
                out.append(f"New spending on {cat}: {fmt_inr(amt)}.")

    if ly is not None and ly.spend > 0:
        ch = change(cur.spend, ly.spend)
        if ch is not None and abs(ch) >= 0.05:
            out.append(f"Versus {cmp.ly_label}, spending is {'up' if ch > 0 else 'down'} {abs(ch) * 100:.0f}% "
                       f"({fmt_inr(ly.spend)} then).")

    if not rec.empty:
        new = rec[rec["is_new"] & rec["active"]]
        for r in new.head(2).itertuples(index=False):
            out.append(f"New recurring payment: {display_name(r.name)}, about {fmt_inr(r.amount)} {r.cadence}.")
        stopped = rec[~rec["active"] & (rec["last"] >= cmp.start - timedelta(days=95))]
        for r in stopped.head(1).itertuples(index=False):
            out.append(f"{display_name(r.name)} ({r.cadence}, {fmt_inr(r.amount)}) has not been charged since "
                       f"{fmt_date(r.last)} – cancelled?")

    if not budgets.empty:
        over = budgets[budgets["used"] > 1]
        if not over.empty:
            names = ", ".join(f"{r.category} ({r.used * 100:.0f}%)" for r in over.head(3).itertuples(index=False))
            out.append(f"Over budget: {names}.")

    cash = float(cur.by_category.get("Cash Withdrawal", 0.0))
    if cash > 0 and cur.spend > 0 and cash / cur.spend >= 0.1:
        out.append(f"{fmt_inr(cash)} was withdrawn as cash – where it went is not tracked.")
    unc = float(cur.rows.loc[cur.rows["category"] == UNCATEGORIZED, "debit"].sum())
    if cur.spend > 0 and unc / max(cur.spend, 1) >= 0.05:
        out.append(f"{fmt_inr(unc)} of spending is uncategorised – run 'fin review' to label it.")
    fees = float(cur.by_category.get("Fees & Charges", 0.0))
    if fees >= 1:
        out.append(f"Bank fees and charges: {fmt_inr(fees)}.")
    return out
