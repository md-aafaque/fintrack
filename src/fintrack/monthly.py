"""Last month's report, made without being asked. `fin schedule run` does this once a day; scheduler.py sees to that.

The report is made as soon as every account has its statement for the month. If one doesn't come (a card that you didn't
use has none), it is made on the 20th without it. When a statement or a correction comes later, it is made again.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, replace
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

from . import analytics as an
from .categorize import Category
from .config import Config
from .printing import make_pdf
from .reconcile import coverage, missing_statements
from .util import is_card, now_iso, read_csv_str, write_csv_atomic

WAIT_UNTIL = 20  # day of the next month
A_WEEK, A_MONTH = timedelta(days=7), timedelta(days=31)


@dataclass
class Month:
    period: an.Period
    waiting_for: list[str]  # accounts whose statement for it isn't there (yet)
    until: date | None  # how long it waits for them; None: no account has its statement, so there is nothing to report
    ready: bool
    made: str  # the day on which its report was made; "" if it wasn't, or if something has changed since then


def recent_months(cfg: Config, edf: pd.DataFrame, imports: pd.DataFrame, today: date) -> list[Month]:
    """Last month and the one before it, whose statements may have come late. A month is left out if there is nothing to
    report and nothing to wait for."""
    last = today.replace(day=1) - timedelta(days=1)
    made = _made(cfg)
    months = []
    for day in (last.replace(day=1) - timedelta(days=1), last):
        period = an.month_period(day.year, day.month)
        there, waiting = _accounts(edf, imports, period)
        there = there if len(_rows(edf, period)) else []
        until = (period.end + timedelta(days=1)).replace(day=WAIT_UNTIL) if there else None
        if there or waiting:
            same = made[(made["month"] == _key(period)) & (made["fingerprint"] == _fingerprint(edf, period))]
            months.append(Month(period, waiting, until, ready=bool(there) and (not waiting or today >= until),
                                made=same["made_at"].iat[0][:10] if len(same) else ""))
    return months


def _accounts(edf: pd.DataFrame, imports: pd.DataFrame, period: an.Period) -> tuple[list[str], list[str]]:
    """The accounts that have their statement for the month, and the ones to wait for."""
    there, waiting = [], []
    missing = missing_statements(edf, imports)
    for acct, spans in coverage(edf, imports).items():
        # a card's statement ends anywhere in the month, so the last one of a card in use can be a month old
        if spans[0][0] > period.end or spans[-1][1] < period.start - (A_MONTH if is_card(acct) else A_WEEK):
            continue  # opened later, or not used any more
        complete = spans[-1][1] >= period.end
        if not complete and not is_card(acct):
            # some files don't print their period, so they seem to end with their last transaction
            later = imports[(imports["account"] == acct) & (imports["imported_at"].str[:10] > period.end.isoformat())]
            complete = bool((later["period_end"] > (period.end - A_WEEK).isoformat()).any())
        hole = any(a == acct and first <= period.end and last >= period.start for a, first, last in missing)
        (there if complete and not hole else waiting).append(acct)
    return there, waiting


def make_due(cfg: Config, edf: pd.DataFrame, cats: dict[str, Category], imports: pd.DataFrame, today: date) -> list[Path]:
    """Make the reports that are ready and not up to date."""
    months = recent_months(cfg, edf, imports, today)
    paths = []
    for i, month in enumerate(months):
        if month.ready and not month.made:
            newer = any(m.made for m in months[i + 1:])  # then that one stays "Latest report.pdf"
            report = replace(cfg.report, latest_copy=cfg.report.latest_copy and not newer)
            paths.append(make_pdf(replace(cfg, report=report), edf, cats, month.period, imports, today))
            made, key = _made(cfg), _key(month.period)
            row = pd.DataFrame([[key, _fingerprint(edf, month.period), now_iso()]], columns=MADE_COLUMNS)
            write_csv_atomic(pd.concat([made[made["month"] != key], row], ignore_index=True), _made_file(cfg))
    return paths


# --------------------------------------------------------------------------- what the last reports were made from

MADE_COLUMNS = ["month", "fingerprint", "made_at"]


def _made_file(cfg: Config) -> Path:
    return cfg.data_dir / "scheduled_reports.csv"


def _made(cfg: Config) -> pd.DataFrame:
    path = _made_file(cfg)
    return read_csv_str(path) if path.exists() else pd.DataFrame(columns=MADE_COLUMNS, dtype=str)


def _key(period: an.Period) -> str:
    return f"{period.start:%Y-%m}"


def _rows(edf: pd.DataFrame, period: an.Period) -> pd.DataFrame:
    return edf[edf["date"].between(period.start.isoformat(), period.end.isoformat())]


def _fingerprint(edf: pd.DataFrame, period: an.Period) -> str:
    text = _rows(edf, period)[["txn_id", "category", "counterparty"]].to_csv(index=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
