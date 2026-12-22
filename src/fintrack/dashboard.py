"""Everything the dashboard and the PDF show, as plain JSON-ready data.

The web UI, the PDF report and the CLI all read from here, so the numbers are identical
wherever you look at them.
"""

from __future__ import annotations

import calendar
from datetime import date, timedelta

import pandas as pd

from . import analytics as an
from .categorize import UNCATEGORIZED, Category
from .config import Config
from .narration import display_name
from .reconcile import balance_gaps, coverage, missing_statements, unchecked
from .util import account_label


def _f(x) -> float | None:
    if x is None:
        return None
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return None if v != v else round(v, 2)


def data_bounds(edf: pd.DataFrame, imports: pd.DataFrame) -> tuple[date, date]:
    cov = coverage(edf, imports)
    return min(iv[0][0] for iv in cov.values()), max(iv[-1][1] for iv in cov.values())


def period_options(data_start: date, data_end: date, fy_start: int = 4) -> dict:
    """Periods worth offering in a picker, newest first."""
    months, quarters, years, fys = [], [], [], []
    y, m = data_end.year, data_end.month
    while date(y, m, 1) >= date(data_start.year, data_start.month, 1):
        months.append({"spec": f"{y}-{m:02d}", "label": f"{calendar.month_abbr[m]} {y}"})
        y, m = (y, m - 1) if m > 1 else (y - 1, 12)
    for yy in range(data_end.year, data_start.year - 1, -1):
        years.append({"spec": str(yy), "label": str(yy)})
        for q in range(4, 0, -1):
            p = an.quarter_period(yy, q)
            if p.start <= data_end and p.end >= data_start:
                quarters.append({"spec": f"{yy}-Q{q}", "label": p.label})
    fy_last = data_end.year if data_end.month >= fy_start else data_end.year - 1
    fy_first = data_start.year if data_start.month >= fy_start else data_start.year - 1
    for s in range(fy_last, fy_first - 1, -1):
        p = an.fy_period(s, fy_start)
        fys.append({"spec": p.label.replace(" ", ""), "label": p.label})
    return {"months": months, "quarters": quarters, "fys": fys, "years": years}


def overview(cfg: Config, edf: pd.DataFrame, cats: dict[str, Category], period: an.Period,
             imports: pd.DataFrame, today: date) -> dict:
    data_start, data_end = data_bounds(edf, imports)
    if period.end < data_start or period.start > data_end:
        raise ValueError(f"No data for {period.label}: your statements cover "
                         f"{data_start:%d %b %Y} to {data_end:%d %b %Y}.")
    cmp = an.compare(edf, period, data_start, data_end)
    cur, prev, ly = cmp.cur, cmp.prev, cmp.ly
    rec = an.recurring(edf, as_of=cmp.end)
    budgets = an.budget_table(cur, an.load_budgets(cfg.budgets_csv))
    insights = an.insights(cmp, edf, rec, budgets, cfg.insights.spike_ratio, cfg.insights.spike_min_amount)

    def trio(attr: str) -> dict:
        return {"cur": _f(getattr(cur, attr)), "prev": _f(getattr(prev, attr)) if prev else None,
                "ly": _f(getattr(ly, attr)) if ly else None}

    kpis = {k: trio(k) for k in ("income", "spend", "net", "invest")}
    kpis["rate"] = {"cur": _f(cur.rate), "prev": _f(prev.rate) if prev else None, "ly": _f(ly.rate) if ly else None}

    if cur.rows["balance"].notna().any():
        held = an.account_balances(edf, cmp.start, cmp.end).sum()
        kpis["opening_balance"], kpis["closing_balance"] = _f(held["opening"]), _f(held["closing"])

    spend_total = cur.spend
    categories = []
    for name in sorted(set(cur.by_category.index) | (set(prev.by_category.index) if prev else set()),
                       key=lambda n: -float(cur.by_category.get(n, 0.0))):
        amt = float(cur.by_category.get(name, 0.0))
        pv = float(prev.by_category.get(name, 0.0)) if prev else None
        if abs(amt) < 0.5 and (pv is None or abs(pv) < 0.5):
            continue
        categories.append({"name": name, "amount": _f(amt), "prev": _f(pv),
                           "share": _f(amt / spend_total) if spend_total > 0 and amt > 0 else None,
                           "change": _f(an.change(amt, pv)) if pv is not None else None})

    income = [{"name": n, "amount": _f(a), "share": _f(a / cur.income) if cur.income > 0 and a > 0 else None}
              for n, a in cur.income_by_category.items()]
    payer_rows = cur.rows[(cur.rows["kind"] == "income") & (cur.rows["credit"] > 0)]
    payers = []
    if not payer_rows.empty:
        g = payer_rows.groupby("counterparty_key").agg(payer=("counterparty", "first"), amount=("credit", "sum"),
                                                       times=("txn_id", "count"))
        payers = [{"name": display_name(r["payer"]), "key": k, "amount": _f(r["amount"]), "count": int(r["times"])}
                  for k, r in g.sort_values("amount", ascending=False).head(6).iterrows()]

    months = an.monthly(edf, cmp.end, 12, data_start)
    monthly = [{"month": r.month, "label": r.start.strftime("%b %Y"), "short": r.start.strftime("%b"),
                "income": _f(r.income), "spend": _f(r.spend), "net": _f(r.net), "invest": _f(r.invest),
                "in_period": bool(r.start <= cmp.end and
                                  date(r.start.year, r.start.month, calendar.monthrange(r.start.year, r.start.month)[1])
                                  >= cmp.start)}
               for r in months.itertuples(index=False)]

    recurring = []
    for r in rec.itertuples(index=False):
        if not r.active and r.last < cmp.end - timedelta(days=120):
            continue
        recurring.append({"name": display_name(r.name), "key": r.key, "category": r.category,
                          "cadence": r.cadence, "amount": _f(r.amount), "annual": _f(r.annual),
                          "next_due": r.next_due.isoformat(), "last": r.last.isoformat(), "active": bool(r.active),
                          "is_new": bool(r.is_new), "variable": bool(r.variable)})

    top = an.top_counterparties(cur.rows, 10)
    keyed = cur.rows[cur.rows["kind"] == "expense"].groupby("counterparty")["counterparty_key"].first()
    top_payees = [{"name": display_name(r.name), "key": str(keyed.get(r.name, "")), "category": r.category,
                   "count": int(r.count), "amount": _f(r.amount)} for r in top.itertuples(index=False)]

    big = an.largest(cur.rows, cfg.insights.large_txn_count, exclude_keys=set(rec["key"]) if not rec.empty else None)
    largest = [{"id": r.txn_id, "date": r.date, "name": display_name(r.counterparty) or r.narration[:40],
                "category": r.category, "amount": _f(r.debit)} for r in big.itertuples(index=False)]

    bal = an.balance_series(edf, cmp.start, cmp.end)
    long_span = (cmp.end - cmp.start).days > 92
    if long_span and not bal.empty:
        bal = bal.groupby(bal["date"].dt.to_period("M")).tail(1)
    balance = [{"date": d.date().isoformat(), "balance": _f(b)} for d, b in zip(bal["date"], bal["balance"])]

    days_left = (period.end - cmp.end).days if period.kind == "month" and cmp.end < period.end else 0
    tax = [{"label": a, "amount": _f(b), "note": c} for a, b, c in an.tax_summary(cur.rows)] \
        if period.kind in ("fy", "year") else []

    cov = coverage(edf, imports)
    missing = [{"account": account_label(acct), "start": a.isoformat(), "end": b.isoformat()}
               for acct, a, b in missing_statements(edf, imports)]
    loose = unchecked(imports)
    gaps = [{"account": account_label(g.account), "after": g.after_date, "at": g.at_date, "missing_net": g.missing_net}
            for g in balance_gaps(edf) if not g.same_day]
    out_total = float(cur.rows["debit"].sum())
    sources = {k: _f(float(v) / out_total) for k, v in cur.rows.groupby("category_source")["debit"].sum().items()} \
        if out_total > 0 else {}
    unc = cur.rows[cur.rows["category"] == UNCATEGORIZED]

    return {
        "period": {"label": period.label, "short": period.short, "kind": period.kind,
                   "start": cmp.start.isoformat(), "end": cmp.end.isoformat(), "partial": cmp.partial,
                   "prev_label": cmp.prev_label if prev else None, "ly_label": cmp.ly_label if ly else None},
        "data": {"start": data_start.isoformat(), "end": data_end.isoformat()},
        "accounts": [account_label(a) for a in sorted(edf["account"].unique())],
        "count": int(cur.n),
        "kpis": kpis,
        "insights": insights,
        "categories": categories,
        "income": income,
        "payers": payers,
        "monthly": monthly,
        "recurring": recurring,
        "top_payees": top_payees,
        "largest": largest,
        "balance": balance,
        "balance_monthly": long_span,
        "tax": tax,
        "budgets": [{"category": r.category, "spent": _f(r.spent), "budget": _f(r.budget), "used": _f(r.used),
                     # what's left per day for the rest of this month (only while the month is in progress)
                     "per_day": _f(max(r.budget - r.spent, 0) / days_left) if days_left else None,
                     "days_left": days_left}
                    for r in budgets.itertuples(index=False)],
        "health": {"coverage": [{"account": account_label(a), "spans": [[s.isoformat(), e.isoformat()] for s, e in ivs]}
                                for a, ivs in cov.items()],
                   "missing": missing, "gaps": gaps, "sources": sources, "unchecked": [account_label(a) for a in loose],
                   "verified": "every transaction reconciles with the running balance printed by the bank" if not gaps and not loose else "",
                   "uncategorized": {"count": int(len(unc)), "amount": _f(unc["debit"].sum())}},
        "generated": today.isoformat(),
    }
