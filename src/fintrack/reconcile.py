"""Integrity checks across the whole ledger.

Because every bank row carries the balance after it, the ledger must form an unbroken
chain: balance[i] = balance[i-1] + amount[i]. A break means transactions are missing -
almost always a statement period you forgot to import.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

import pandas as pd

from .util import parse_date


@dataclass
class Gap:
    account: str
    after_date: str
    at_date: str
    txn_id: str
    expected: float
    actual: float

    @property
    def missing_net(self) -> float:
        """Net money movement that is unaccounted for between the two rows."""
        return round(self.actual - self.expected, 2)

    @property
    def same_day(self) -> bool:
        return self.after_date == self.at_date


def balance_gaps(df: pd.DataFrame) -> list[Gap]:
    gaps: list[Gap] = []
    if df.empty:
        return gaps
    for acct, g in df.groupby("account", sort=True):
        g = g.sort_values(["date", "day_seq"], kind="stable")
        prev_bal: int | None = None
        prev_date = ""
        for row in g.itertuples(index=False):
            amt = round(row.credit * 100) - round(row.debit * 100)
            if pd.isna(row.balance):  # checked together with the next row that has a balance
                prev_bal = None if prev_bal is None else prev_bal + amt
                continue
            bal = round(row.balance * 100)
            if prev_bal is not None and prev_bal + amt != bal:
                gaps.append(Gap(acct, prev_date, row.date, row.txn_id, (prev_bal + amt) / 100, bal / 100))
            prev_bal, prev_date = bal, row.date
    return gaps


def merge_intervals(intervals: list[tuple[date, date]]) -> list[tuple[date, date]]:
    out: list[tuple[date, date]] = []
    for start, end in sorted(intervals):
        if out and start <= out[-1][1] + timedelta(days=1):
            out[-1] = (out[-1][0], max(out[-1][1], end))
        else:
            out.append((start, end))
    return out


def coverage(df: pd.DataFrame, imports: pd.DataFrame) -> dict[str, list[tuple[date, date]]]:
    """Date ranges covered by imported statements, per account."""
    spans: dict[str, list[tuple[date, date]]] = {}
    for row in imports.itertuples(index=False):
        s, e = parse_date(row.period_start), parse_date(row.period_end)
        if s and e and row.account:
            spans.setdefault(row.account, []).append((s, e))
    for acct, g in df.groupby("account") if not df.empty else []:
        if acct not in spans:
            spans[acct] = [(date.fromisoformat(g["date"].min()), date.fromisoformat(g["date"].max()))]
    return {acct: merge_intervals(iv) for acct, iv in spans.items()}


def holes(intervals: list[tuple[date, date]]) -> list[tuple[date, date]]:
    return [(a[1] + timedelta(days=1), b[0] - timedelta(days=1)) for a, b in zip(intervals, intervals[1:])]
