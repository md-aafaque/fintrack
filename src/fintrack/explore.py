"""Exploring transactions: rich filters, day views, calendars, look-ahead, alerts, people balances,
payee/category profiles and global search. Pure functions over the enriched ledger (analytics.enrich).
"""

from __future__ import annotations

import calendar
import hashlib
import re
from dataclasses import dataclass, field
from datetime import date, timedelta

import numpy as np
import pandas as pd

from . import analytics as an
from .categorize import PEOPLE
from .narration import display_name
from .util import parse_date

# --------------------------------------------------------------------------- search syntax

_AMOUNT = re.compile(r"^(>=|<=|>|<|=)?(?:₹|rs\.?)?([\d,]*\.?\d+)(k|l|cr)?$", re.I)
_MULT = {"k": 1e3, "l": 1e5, "cr": 1e7}


@dataclass
class Query:
    text: list[str] = field(default_factory=list)  # every word must match payee/narration/category/note/tags
    min: float | None = None
    max: float | None = None
    exact: list[float] = field(default_factory=list)  # explicit amounts: =500, ₹500, 2k
    numbers: list[tuple[float, str]] = field(default_factory=list)  # bare numbers: amount OR digits in the text
    tags: list[str] = field(default_factory=list)
    cats: list[str] = field(default_factory=list)


def parse_query(q: str) -> Query:
    """'swiggy >500 <2k #goa cat:food 1499' -> structured filters."""
    out = Query()
    for tok in (q or "").split():
        low = tok.lower()
        if low.startswith("#") and len(tok) > 1:
            out.tags.append(tok[1:].lower())
            continue
        if low.startswith("tag:") and len(tok) > 4:
            out.tags.append(tok[4:].lower())
            continue
        if low.startswith(("cat:", "category:")):
            out.cats.append(tok.split(":", 1)[1].lower())
            continue
        m = _AMOUNT.match(tok.replace(",", ""))
        if m and (m.group(1) or m.group(3) or tok.startswith(("₹", "Rs", "rs"))):
            v = float(m.group(2)) * _MULT.get((m.group(3) or "").lower(), 1)
            op = m.group(1) or "="
            if op in (">", ">="):
                out.min = v + (0.005 if op == ">" else 0)
            elif op in ("<", "<="):
                out.max = v - (0.005 if op == "<" else 0)
            else:
                out.exact.append(v)
            continue
        if m and not m.group(1):  # a bare number: an amount, or digits of a reference number
            out.numbers.append((float(m.group(2)), tok.replace(",", "")))
            continue
        out.text.append(tok)
    return out


def filter_transactions(edf: pd.DataFrame, *, start: date | None = None, end: date | None = None,
                        category: str = "", payee: str = "", direction: str = "", q: str = "",
                        channel: str = "", account: str = "", tag: str = "", min_amount: float | None = None,
                        max_amount: float | None = None, sort: str = "date_desc") -> pd.DataFrame:
    rows = edf
    if start:
        rows = rows[rows["date"] >= start.isoformat()]
    if end:
        rows = rows[rows["date"] <= end.isoformat()]
    if category:
        rows = rows[rows["category"] == category]
    if payee:
        rows = rows[rows["counterparty_key"] == payee]
    if direction == "in":
        rows = rows[rows["credit"] > 0]
    elif direction == "out":
        rows = rows[rows["debit"] > 0]
    if channel:
        rows = rows[rows["channel"] == channel.upper()]
    if account:
        rows = rows[rows["account"] == account]
    def tagged(frame: pd.DataFrame, t: str, prefix: bool) -> pd.Series:
        return frame["tags"].str.lower().str.split(";").apply(
            lambda xs: any((x.strip().startswith(t) if prefix else x.strip() == t) for x in xs))

    if tag:  # the tag filter is exact (ignoring case) ...
        rows = rows[tagged(rows, tag.strip().lower(), False)]
    query = parse_query(q)
    for t in query.tags:  # ... while "#goa" typed in the search box finds "Goa trip" too
        rows = rows[tagged(rows, t, True)]
    for c in query.cats:
        rows = rows[rows["category"].str.lower().str.contains(c, regex=False)]
    size = rows["debit"].where(rows["debit"] > 0, rows["credit"])
    lo = min_amount if min_amount is not None else query.min
    hi = max_amount if max_amount is not None else query.max
    if lo is not None:
        rows, size = rows[size >= lo], size[size >= lo]
    if hi is not None:
        rows, size = rows[size <= hi], size[size <= hi]
    if query.text or query.exact or query.numbers:
        hay = (rows["counterparty"] + " " + rows["orig_name"] + " " + rows["narration"].str.upper() + " "
               + rows["category"].str.upper() + " " + rows["note"].str.upper() + " " + rows["tags"].str.upper()
               + " " + rows["ref_no"].str.upper())
        mask = pd.Series(True, index=rows.index)
        for v in query.exact:
            mask &= (size - v).abs() < 0.005
        for v, raw in query.numbers:
            mask &= ((size - v).abs() < 0.005) | hay.str.contains(raw, regex=False)
        for word in query.text:
            mask &= hay.str.contains(word.upper(), regex=False)
        rows = rows[mask]
    order = {"date_desc": (["date", "day_seq"], False), "date_asc": (["date", "day_seq"], True)}
    if sort in ("amount_desc", "amount_asc"):
        mag = rows["debit"].where(rows["debit"] > 0, rows["credit"])
        return rows.assign(_mag=mag).sort_values(["_mag", "date"], ascending=sort == "amount_asc").drop(columns="_mag")
    cols, asc = order.get(sort, order["date_desc"])
    return rows.sort_values(cols, ascending=asc, kind="stable")


def summarize(rows: pd.DataFrame) -> dict:
    outs = rows[rows["debit"] > 0]
    biggest = outs.sort_values("debit", ascending=False).head(1)
    return {
        "count": int(len(rows)),
        "money_in": round(float(rows["credit"].sum()), 2),
        "money_out": round(float(rows["debit"].sum()), 2),
        "net": round(float(rows["credit"].sum() - rows["debit"].sum()), 2),
        "avg_out": round(float(outs["debit"].mean()), 2) if len(outs) else None,
        "median_out": round(float(outs["debit"].median()), 2) if len(outs) else None,
        "biggest": None if biggest.empty else {"id": biggest["txn_id"].iat[0], "amount": round(float(biggest["debit"].iat[0]), 2),
                                               "payee": display_name(biggest["counterparty"].iat[0]), "date": biggest["date"].iat[0]},
        "first": rows["date"].min() if len(rows) else None,
        "last": rows["date"].max() if len(rows) else None,
        "days": int(rows["date"].nunique()),
    }


def monthly_of(rows: pd.DataFrame) -> list[dict]:
    if rows.empty:
        return []
    g = rows.groupby("month").agg(out=("debit", "sum"), inn=("credit", "sum"), n=("txn_id", "count"))
    first, last = rows["date"].min()[:7], rows["date"].max()[:7]
    months, (y, m) = [], (int(first[:4]), int(first[5:7]))
    while f"{y}-{m:02d}" <= last:
        months.append(f"{y}-{m:02d}")
        y, m = (y, m + 1) if m < 12 else (y + 1, 1)
    out = []
    for key in months:
        r = g.loc[key] if key in g.index else None
        out.append({"month": key, "label": date.fromisoformat(key + "-01").strftime("%b %Y"),
                    "short": date.fromisoformat(key + "-01").strftime("%b"),
                    "out": round(float(r["out"]), 2) if r is not None else 0.0,
                    "in": round(float(r["inn"]), 2) if r is not None else 0.0,
                    "count": int(r["n"]) if r is not None else 0})
    return out


# --------------------------------------------------------------------------- day view & calendar

def row_dict(r) -> dict:
    return {"id": r.txn_id, "date": r.date, "payee": display_name(r.counterparty) or r.narration[:40],
            "payee_key": r.counterparty_key, "narration": r.narration, "amount": round(r.amount, 2),
            "category": r.category, "source": r.category_source, "note": r.note, "tags": r.tags,
            "channel": r.channel, "balance": None if pd.isna(r.balance) else round(r.balance, 2),
            "account": r.account}


def day_view(edf: pd.DataFrame, day: date, around: int = 0) -> dict:
    around = max(0, min(int(around), 15))
    start, end = day - timedelta(days=around), day + timedelta(days=around)
    rows = edf[(edf["date"] >= start.isoformat()) & (edf["date"] <= end.isoformat())].sort_values(["account", "date", "day_seq"])
    days = []
    for d in pd.date_range(start, end).date:
        sub = rows[rows["date"] == d.isoformat()]
        held = an.account_balances(edf, d, d).sum() if sub["balance"].notna().any() else None
        days.append({
            "date": d.isoformat(), "count": int(len(sub)),
            "money_in": round(float(sub["credit"].sum()), 2), "money_out": round(float(sub["debit"].sum()), 2),
            "opening": None if held is None else round(float(held["opening"]), 2),
            "closing": None if held is None else round(float(held["closing"]), 2),
            "rows": [row_dict(r) for r in sub.itertuples(index=False)],
        })
    data_min, data_max = edf["date"].min(), edf["date"].max()
    prev_day = edf.loc[edf["date"] < start.isoformat(), "date"].max() if start.isoformat() > data_min else None
    next_day = edf.loc[edf["date"] > end.isoformat(), "date"].min() if end.isoformat() < data_max else None
    return {"date": day.isoformat(), "around": around, "days": days,
            "prev_with_data": prev_day if isinstance(prev_day, str) else None,
            "next_with_data": next_day if isinstance(next_day, str) else None}


def calendar_days(edf: pd.DataFrame, start: date, end: date) -> dict:
    rows = an.rows_between(edf, start, end)
    g = rows.groupby("date").agg(spend=("spend", "sum"), out=("debit", "sum"), income=("income", "sum"),
                                 inn=("credit", "sum"), n=("txn_id", "count"))
    days = []
    for d in pd.date_range(start, end).date:
        k = d.isoformat()
        r = g.loc[k] if k in g.index else None
        days.append({"date": k, "spend": round(float(max(r["spend"], 0)), 2) if r is not None else 0.0,
                     "out": round(float(r["out"]), 2) if r is not None else 0.0,
                     "income": round(float(max(r["income"], 0)), 2) if r is not None else 0.0,
                     "in": round(float(r["inn"]), 2) if r is not None else 0.0,
                     "count": int(r["n"]) if r is not None else 0})
    spends = [x["spend"] for x in days if x["spend"] > 0]
    scale = float(np.percentile(spends, 90)) if spends else 0.0  # one huge day shouldn't wash out the rest
    weekday = rows[rows["spend"] > 0].groupby("weekday")["spend"].sum()
    n_weeks = max(1, len(days) / 7)
    by_weekday = [{"day": w, "avg": round(float(weekday.get(w, 0.0)) / n_weeks, 2)}
                  for w in ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")]
    return {"start": start.isoformat(), "end": end.isoformat(), "days": days, "scale": round(scale, 2),
            "total_spend": round(float(rows["spend"].clip(lower=0).sum()), 2),
            "total_income": round(float(rows["income"].clip(lower=0).sum()), 2),
            "no_spend_days": sum(1 for x in days if x["spend"] == 0), "by_weekday": by_weekday,
            "data_end": edf["date"].max()}


# --------------------------------------------------------------------------- look-ahead

def _recurring_both(edf: pd.DataFrame, as_of: date) -> pd.DataFrame:
    out = an.recurring(edf, as_of)
    out["direction"] = "out"
    inc = edf[(edf["credit"] > 0) & (edf["kind"] == "income")].copy()
    inc["debit"] = inc["credit"]
    rin = an.recurring(inc, as_of)
    rin["direction"] = "in"
    return pd.concat([out, rin], ignore_index=True) if not rin.empty else out


def _step(d: date, cadence: str, day_of_month: int) -> date:
    if cadence == "weekly":
        return d + timedelta(days=7)
    months = {"monthly": 1, "quarterly": 3, "yearly": 12}[cadence]
    y, m = d.year, d.month + months
    while m > 12:
        y, m = y + 1, m - 12
    return date(y, m, min(day_of_month, calendar.monthrange(y, m)[1]))


def upcoming(edf: pd.DataFrame, days: int = 31) -> dict:
    """Expected recurring money in/out after your latest statement, and a projected balance."""
    as_of = date.fromisoformat(edf["date"].max())
    horizon = as_of + timedelta(days=days)
    rec = _recurring_both(edf, as_of)
    items = []
    for r in rec.itertuples(index=False):
        if not r.active:
            continue
        d = r.next_due
        while d <= horizon:
            if d > as_of:
                items.append({"date": d.isoformat(), "name": display_name(r.name), "key": r.key, "category": r.category,
                              "amount": round(float(r.amount), 2), "direction": r.direction, "cadence": r.cadence,
                              "variable": bool(r.variable)})
            d = _step(d, r.cadence, r.last.day)
    items.sort(key=lambda x: (x["date"], x["direction"] != "in"))

    # day-to-day spending that isn't one of the recurring payments, averaged over the last 90 days
    recurring_keys = set(rec.loc[rec["direction"] == "out", "key"]) if not rec.empty else set()
    recent = edf[(edf["date"] > (as_of - timedelta(days=90)).isoformat()) & (edf["kind"] == "expense")]
    casual = recent[~recent["counterparty_key"].isin(recurring_keys)]["spend"].clip(lower=0).sum()
    per_day = float(casual) / 90.0

    last_bal = edf[edf["balance"].notna()].sort_values(["date", "day_seq"]).groupby("account").tail(1)
    balance = float(last_bal["balance"].sum()) if not last_bal.empty else None
    series = []
    if balance is not None:
        b = balance
        by_date: dict[str, float] = {}
        for it in items:
            by_date[it["date"]] = by_date.get(it["date"], 0.0) + (it["amount"] if it["direction"] == "in" else -it["amount"])
        series.append({"date": as_of.isoformat(), "balance": round(b, 2)})
        for i in range(1, days + 1):
            d = as_of + timedelta(days=i)
            b += by_date.get(d.isoformat(), 0.0) - per_day
            series.append({"date": d.isoformat(), "balance": round(b, 2)})
    # the dip worth warning about is in the days ahead, and only if it goes below today's balance
    ahead = series[1:]
    low = min(ahead, key=lambda s: s["balance"]) if ahead else None
    if low and balance is not None and low["balance"] >= balance:
        low = None
    # the first month end after the statement (a statement that ends on 31 Oct projects to 30 Nov)
    month_end = date(as_of.year, as_of.month, calendar.monthrange(as_of.year, as_of.month)[1])
    if month_end <= as_of:
        nxt = month_end + timedelta(days=1)
        month_end = date(nxt.year, nxt.month, calendar.monthrange(nxt.year, nxt.month)[1])
    at_month_end = next((s for s in ahead if s["date"] == month_end.isoformat()), None)
    return {"as_of": as_of.isoformat(), "horizon": horizon.isoformat(), "items": items,
            "expected_in": round(sum(i["amount"] for i in items if i["direction"] == "in"), 2),
            "expected_out": round(sum(i["amount"] for i in items if i["direction"] == "out"), 2),
            "daily_spend": round(per_day, 2), "balance_now": None if balance is None else round(balance, 2),
            "series": series, "lowest": low, "month_end": at_month_end}


# --------------------------------------------------------------------------- things to check

def _alert_id(kind: str, ids: list[str]) -> str:
    return hashlib.sha1((kind + "|" + "|".join(sorted(ids))).encode()).hexdigest()[:12]


def alerts(edf: pd.DataFrame, start: date, end: date, dismissed: set[str] | None = None) -> list[dict]:
    """Payments worth a second look inside [start, end]."""
    dismissed = dismissed or set()
    found: list[dict] = []
    rows = an.rows_between(edf, start, end)
    outs = rows[(rows["debit"] > 0) & ~rows["kind"].isin(["transfer"]) & (rows["category"] != "Cash Withdrawal")]

    # 1. same payee, same amount, within 2 days -> possible double charge
    for key, g in outs[outs["counterparty_key"] != ""].groupby("counterparty_key"):
        g = g.sort_values(["date", "day_seq"])
        for amt, gg in g.groupby("debit"):
            if amt < 100 or len(gg) < 2:
                continue
            ds = [date.fromisoformat(x) for x in gg["date"]]
            for i in range(1, len(ds)):
                if (ds[i] - ds[i - 1]).days <= 2:
                    ids = [gg["txn_id"].iat[i - 1], gg["txn_id"].iat[i]]
                    found.append({"type": "duplicate", "severity": "high",
                                  "title": f"Possible double charge: {display_name(gg['counterparty'].iat[i])}",
                                  "detail": f"Two payments of ₹{amt:,.0f} on {ds[i - 1]:%d %b} and {ds[i]:%d %b}.",
                                  "ids": ids, "date": ds[i].isoformat(), "amount": float(amt)})
    # 2. unusually large for this payee, or a big first payment to someone new (one pass per payee)
    hist = edf[(edf["debit"] > 0) & (edf["counterparty_key"] != "")].sort_values(["date", "day_seq"])
    in_window = set(outs["txn_id"])
    s, e = start.isoformat(), end.isoformat()
    for _key, g in hist.groupby("counterparty_key", sort=False):
        if not (g["date"] >= s).any() or not (g["date"] <= e).any():
            continue
        seen_amounts: list[float] = []
        for r in g.itertuples(index=False):
            if r.txn_id in in_window and r.debit >= 1000:
                if len(seen_amounts) >= 4:
                    med = float(np.median(seen_amounts))
                    if r.debit >= max(3 * med, med + 2000):
                        found.append({"type": "unusual", "severity": "medium",
                                      "title": f"Unusually large: {display_name(r.counterparty)}",
                                      "detail": f"₹{r.debit:,.0f} on {date.fromisoformat(r.date):%d %b}; usually about ₹{med:,.0f}.",
                                      "ids": [r.txn_id], "date": r.date, "amount": float(r.debit)})
                elif not seen_amounts and r.debit >= 5000 and r.category not in ("Investments", "Rent & Home", "Credit Card Bill"):
                    found.append({"type": "new_payee", "severity": "low",
                                  "title": f"First payment to {display_name(r.counterparty)}",
                                  "detail": f"₹{r.debit:,.0f} on {date.fromisoformat(r.date):%d %b} - a payee you haven't paid before.",
                                  "ids": [r.txn_id], "date": r.date, "amount": float(r.debit)})
            seen_amounts.append(float(r.debit))
    # 3. subscription / fixed bill price change
    rec = an.recurring(edf, end)
    for r in rec.itertuples(index=False):
        if r.variable or not r.active:
            continue
        g = hist[hist["counterparty_key"] == r.key].sort_values("date")
        if len(g) < 3:
            continue
        last, prev = float(g["debit"].iat[-1]), float(g["debit"].iloc[:-1].median())
        if g["date"].iat[-1] >= start.isoformat() and prev > 0 and abs(last - prev) / prev >= 0.05 and abs(last - prev) >= 10:
            found.append({"type": "price_change", "severity": "medium",
                          "title": f"{display_name(r.name)} {'went up' if last > prev else 'went down'}",
                          "detail": f"Now ₹{last:,.0f} (was ₹{prev:,.0f}) - {((last - prev) / prev) * 100:+.0f}%.",
                          "ids": [g["txn_id"].iat[-1]], "date": g["date"].iat[-1], "amount": last})
    out = []
    seen = set()
    for a in found:
        a["id"] = _alert_id(a["type"], a["ids"])
        if a["id"] in dismissed or a["id"] in seen:
            continue
        seen.add(a["id"])
        out.append(a)
    rank = {"high": 0, "medium": 1, "low": 2}
    out.sort(key=lambda a: (rank[a["severity"]], a["date"]), reverse=False)
    return out


# --------------------------------------------------------------------------- people, payees, categories

def people_balances(edf: pd.DataFrame) -> list[dict]:
    rows = edf[(edf["category"] == PEOPLE) & (edf["counterparty_key"] != "")]
    if rows.empty:
        return []
    g = rows.groupby("counterparty_key").agg(name=("counterparty", "first"), sent=("debit", "sum"),
                                             received=("credit", "sum"), n=("txn_id", "count"), last=("date", "max"))
    out = [{"key": k, "name": display_name(r["name"]), "sent": round(float(r["sent"]), 2),
            "received": round(float(r["received"]), 2), "net": round(float(r["received"] - r["sent"]), 2),
            "count": int(r["n"]), "last": r["last"], "both_ways": bool(r["sent"] > 0 and r["received"] > 0)}
           for k, r in g.iterrows()]
    out.sort(key=lambda p: -(p["sent"] + p["received"]))
    return out


def payee_profile(edf: pd.DataFrame, key: str) -> dict:
    rows = edf[edf["counterparty_key"] == key]
    if rows.empty:
        return {}
    outs = rows[rows["debit"] > 0]
    first, last = date.fromisoformat(rows["date"].min()), date.fromisoformat(rows["date"].max())
    months_active = max(1.0, an.months_equivalent(first, last))
    return {"monthly": monthly_of(rows), "first": first.isoformat(), "last": last.isoformat(),
            "avg_out": round(float(outs["debit"].mean()), 2) if len(outs) else None,
            "median_out": round(float(outs["debit"].median()), 2) if len(outs) else None,
            "per_month": round(len(outs) / months_active, 1), "biggest": round(float(outs["debit"].max()), 2) if len(outs) else None,
            "categories": rows["category"].value_counts().head(3).to_dict()}


def category_profile(edf: pd.DataFrame, name: str, start: date | None = None, end: date | None = None) -> dict:
    rows = edf[edf["category"] == name]
    if rows.empty:
        return {"monthly": [], "payees": [], "total": 0.0, "count": 0, "avg_month": 0.0, "value_kind": "spend"}
    period_rows = rows
    if start and end:
        period_rows = an.rows_between(rows, start, end)
    value = "spend" if (rows["kind"] == "expense").any() else ("income" if (rows["kind"] == "income").any() else "invest")
    g = period_rows.groupby("counterparty_key").agg(name=("counterparty", "first"), v=(value, "sum"), n=("txn_id", "count"))
    g = g[g["v"].abs() >= 1].sort_values("v", ascending=False).head(12)
    monthly = monthly_of(rows)
    for m in monthly:
        sub = rows[rows["month"] == m["month"]]
        m["value"] = round(float(sub[value].sum()), 2)
    recent = [m["value"] for m in monthly[-12:]]
    return {"monthly": monthly[-24:], "value_kind": value, "total": round(float(period_rows[value].sum()), 2),
            "avg_month": round(float(np.mean(recent)), 2) if recent else 0.0, "count": int(len(period_rows)),
            "payees": [{"key": k, "name": display_name(r["name"]), "amount": round(float(r["v"]), 2), "count": int(r["n"])}
                       for k, r in g.iterrows()]}


def tag_summary(edf: pd.DataFrame) -> list[dict]:
    tagged = edf[edf["tags"] != ""]
    if tagged.empty:
        return []
    exploded = tagged.assign(tag=tagged["tags"].str.split(";")).explode("tag")
    exploded["tag"] = exploded["tag"].str.strip()
    exploded = exploded[exploded["tag"] != ""]
    out = []
    for tag, g in exploded.groupby(exploded["tag"].str.lower()):
        out.append({"tag": g["tag"].iat[0], "count": int(len(g)), "spend": round(float(g["spend"].clip(lower=0).sum()), 2),
                    "out": round(float(g["debit"].sum()), 2), "in": round(float(g["credit"].sum()), 2),
                    "first": g["date"].min(), "last": g["date"].max(),
                    "top_categories": g.groupby("category")["debit"].sum().sort_values(ascending=False).head(3).round(2).to_dict()})
    out.sort(key=lambda t: t["last"], reverse=True)
    return out


# --------------------------------------------------------------------------- global search (command palette)

def search_all(edf: pd.DataFrame, categories: list[str], q: str, limit: int = 6) -> dict:
    q = (q or "").strip()
    res = {"payees": [], "categories": [], "tags": [], "day": None, "transactions": []}
    if not q:
        return res
    up = q.upper()
    names = edf[edf["counterparty_key"] != ""].groupby("counterparty_key").agg(
        name=("counterparty", "first"), alt=("orig_name", lambda s: " ".join(set(s))), n=("txn_id", "count"),
        total=("debit", "sum"))
    hit = names[names["name"].str.contains(up, regex=False) | names["alt"].str.contains(up, regex=False)]
    res["payees"] = [{"key": k, "name": display_name(r["name"]), "count": int(r["n"]), "total": round(float(r["total"]), 2)}
                     for k, r in hit.sort_values("total", ascending=False).head(limit).iterrows()]
    res["categories"] = [c for c in categories if q.lower() in c.lower()][:limit]
    res["tags"] = [t["tag"] for t in tag_summary(edf) if q.lower() in t["tag"].lower()][:limit]
    d = parse_date(q) or _loose_date(q, date.fromisoformat(edf["date"].max()))
    if d and edf["date"].min() <= d.isoformat() <= edf["date"].max():
        res["day"] = d.isoformat()
    rows = filter_transactions(edf, q=q).head(limit)
    res["transactions"] = [row_dict(r) for r in rows.itertuples(index=False)]
    return res


_MONTHS = {m.lower(): i for i, m in enumerate(calendar.month_abbr) if m}


def _loose_date(q: str, ref: date) -> date | None:
    """'14 oct' / 'oct 14' -> the most recent such date on or before the data end."""
    m = re.fullmatch(r"(\d{1,2})\s*([a-z]{3})[a-z]*|([a-z]{3})[a-z]*\s*(\d{1,2})", q.strip().lower())
    if not m:
        return None
    day, mon = (m.group(1), m.group(2)) if m.group(1) else (m.group(4), m.group(3))
    if mon not in _MONTHS:
        return None
    for y in (ref.year, ref.year - 1):
        try:
            d = date(y, _MONTHS[mon], int(day))
        except ValueError:
            return None
        if d <= ref:
            return d
    return None
