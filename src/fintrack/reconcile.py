"""Integrity checks across the whole ledger.

Because every bank row carries the balance after it, the ledger must form an unbroken
chain: balance[i] = balance[i-1] + amount[i]. A break means transactions are missing -
almost always a statement period you forgot to import.

A credit card's rows have no balance. There each statement was checked against its own totals at the import, and what
you owed at the end of one has to be what the next one starts with.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

import pandas as pd

from .util import is_card, parse_date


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


def really_imported(df: pd.DataFrame, imports: pd.DataFrame) -> pd.DataFrame:
    """The imports without the files whose transactions are gone. Up to version 0.3.0, that happened to a file that was
    imported while the AI was labelling payees; it can also be an old backup of the ledger."""
    nothing_new = imports["added"].isin(["", "0"])
    return imports[nothing_new | imports["archived_as"].isin(set(df["source_file"]))]


def coverage(df: pd.DataFrame, imports: pd.DataFrame) -> dict[str, list[tuple[date, date]]]:
    """Date ranges covered by imported statements, per account."""
    spans: dict[str, list[tuple[date, date]]] = {}
    for row in really_imported(df, imports).itertuples(index=False):
        s, e = parse_date(row.period_start), parse_date(row.period_end)
        if s and e and row.account:
            spans.setdefault(row.account, []).append((s, e))
    for acct, g in df.groupby("account") if not df.empty else []:
        if acct not in spans:
            spans[acct] = [(date.fromisoformat(g["date"].min()), date.fromisoformat(g["date"].max()))]
    return {acct: merge_intervals(iv) for acct, iv in spans.items()}


def _paise(text: str) -> int | None:
    return round(float(text) * 100) if text else None


def _uncovered(start: date, end: date, spans: list[tuple[date, date]]) -> list[tuple[date, date]]:
    out = []
    for s, e in spans:
        if s <= end and e >= start:
            if s > start:
                out.append((start, s - timedelta(days=1)))
            start = e + timedelta(days=1)
    return out + ([(start, end)] if start <= end else [])


def missing_statements(df: pd.DataFrame, imports: pd.DataFrame) -> list[tuple[str, date, date]]:
    """Days between two statements that no file covers: (account, first day, last day). Not if the later statement starts
    with the balance that the earlier one ended with, because then there was no transaction on those days: some files
    don't print their period, only their transactions. Also the days of a file whose transactions are gone."""
    there = really_imported(df, imports)
    gone = imports.drop(there.index)
    covered = coverage(df, imports)
    found = []
    for acct in sorted({*covered, *gone["account"]}):
        spans = covered.get(acct, [])
        missing = [days for r in gone[gone["account"] == acct].itertuples(index=False)
                   if (s := parse_date(r.period_start)) and (e := parse_date(r.period_end)) for days in _uncovered(s, e, spans)]
        rows = there[there["account"] == acct]
        for (_, end), (start, _) in zip(spans, spans[1:]):
            before = [_paise(x) for x in rows.loc[rows["period_end"] == end.isoformat(), "closing_balance"]]
            after = [_paise(x) for x in rows.loc[rows["period_start"] == start.isoformat(), "opening_balance"]]
            pairs = [(a, b) for a in before for b in after if a is not None and b is not None]
            if not pairs and is_card(acct):
                continue  # a card's file without totals says nothing about the days around it
            if not any(abs(a - b) <= 50 for a, b in pairs):  # HDFC rounds what is due on a card to whole rupees
                missing.append((end + timedelta(days=1), start - timedelta(days=1)))
        found += [(acct, a, b) for a, b in merge_intervals(missing)]
    return found


def unchecked(imports: pd.DataFrame) -> list[str]:
    """Accounts with a statement that had nothing to check its amounts against, or was imported although they are wrong.
    A checked file for the same days makes up for it."""
    out = []
    for acct, rows in imports.groupby("account", sort=True):
        days = {kind: [(s, e) for r in g.itertuples(index=False)
                       if (s := parse_date(r.period_start)) and (e := parse_date(r.period_end))]
                for kind, g in rows.groupby("verified")}
        checked = merge_intervals(days.get("yes", []))
        if any(not any(a <= start and end <= b for a, b in checked) for start, end in days.get("no", [])):
            out.append(acct)
    return out


def what_was_checked(df: pd.DataFrame) -> str:
    """What "verified" means for your accounts and cards."""
    cards = {is_card(a) for a in df["account"].unique()}
    return " and ".join(text for card, text in [
        (False, "every transaction reconciles with the running balance printed by the bank"),
        (True, "every card statement adds up to its own totals")] if card in cards)
