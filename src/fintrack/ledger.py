"""The ledger: one CSV row per bank transaction, de-duplicated by a deterministic id.

Transaction id = hash(account, date, signed amount, balance-after, occurrence#).
The running balance makes ids unique even when you pay the same tea stall ₹20 twice
in a day, and the same transaction always gets the same id no matter which statement
(PDF, CSV, monthly, quarterly, overlapping) it came from - so re-importing is harmless.

A credit card's statement has no balance, so there the ledger decides which rows it already has: see card_ids().
"""

from __future__ import annotations

import hashlib
import re
import shutil
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

from .config import Config
from .narration import parse_card_narration, parse_narration
from .parsing import ParsedStatement, RawTxn
from .util import read_csv_str, write_csv_atomic

LEDGER_COLUMNS = [
    "txn_id", "account", "date", "day_seq", "narration", "ref_no", "debit", "credit", "balance",
    "channel", "counterparty", "counterparty_key", "category", "category_source", "note",
    "source_file", "imported_at",
    # the payee as parsed from the bank's text; counterparty/_key above may be a merged payee
    "orig_name", "orig_key",
    "tags",  # your tags (from annotations.csv), ";"-separated
]
_NUMERIC = ("debit", "credit", "balance")
_TEXT = [c for c in LEDGER_COLUMNS if c not in (*_NUMERIC, "day_seq")]

IMPORT_COLUMNS = [
    "sha256", "file_name", "archived_as", "account", "period_start", "period_end", "rows", "added",
    "duplicates", "opening_balance", "closing_balance", "verified", "method", "imported_at",
]
MAX_BACKUPS = 30


def coerce(df: pd.DataFrame) -> pd.DataFrame:
    """Normalise column set and dtypes (text stays text, money becomes float)."""
    df = df.copy()
    for c in LEDGER_COLUMNS:
        if c not in df.columns:
            df[c] = ""
    df = df[LEDGER_COLUMNS].copy()
    for c in _TEXT:
        df[c] = df[c].astype("object").where(df[c].notna(), "").astype(str)
    df["debit"] = pd.to_numeric(df["debit"], errors="coerce").fillna(0.0).astype("float64")
    df["credit"] = pd.to_numeric(df["credit"], errors="coerce").fillna(0.0).astype("float64")
    df["balance"] = pd.to_numeric(df["balance"], errors="coerce").astype("float64")
    df["day_seq"] = pd.to_numeric(df["day_seq"], errors="coerce").fillna(0).astype("int64")
    # ledgers written before payee merging existed: the parsed payee is the original
    missing = df["orig_key"] == ""
    if missing.any():
        df.loc[missing, "orig_key"] = df.loc[missing, "counterparty_key"]
        df.loc[missing, "orig_name"] = df.loc[missing, "counterparty"]
    return df


def empty_ledger() -> pd.DataFrame:
    return coerce(pd.DataFrame(columns=LEDGER_COLUMNS))


def load_ledger(cfg: Config) -> pd.DataFrame:
    if not cfg.transactions_csv.exists():
        return empty_ledger()
    return coerce(read_csv_str(cfg.transactions_csv))


def _backup(path: Path, backups_dir: Path) -> None:
    if not path.exists():
        return
    backups_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    shutil.copy2(path, backups_dir / f"{path.stem}-{stamp}{path.suffix}")
    for old in sorted(backups_dir.glob(f"{path.stem}-*{path.suffix}"))[:-MAX_BACKUPS]:
        old.unlink(missing_ok=True)


def save_ledger(cfg: Config, df: pd.DataFrame) -> None:
    df = coerce(df).sort_values(["account", "date", "day_seq"], kind="stable").reset_index(drop=True)
    _backup(cfg.transactions_csv, cfg.backups_dir)
    out = df.copy()
    out["debit"] = [f"{v:.2f}" if v else "" for v in out["debit"]]
    out["credit"] = [f"{v:.2f}" if v else "" for v in out["credit"]]
    out["balance"] = ["" if pd.isna(v) else f"{v:.2f}" for v in out["balance"]]
    out["day_seq"] = out["day_seq"].astype(str)
    write_csv_atomic(out, cfg.transactions_csv)


# --------------------------------------------------------------------------- ids & merge

def _base_key(account: str, t: RawTxn) -> str:
    key = f"{account}|{t.date.isoformat()}|{t.amount}"
    if t.balance is not None:
        return f"{key}|{t.balance}"
    return f"{key}|{re.sub(r'[^A-Z0-9]', '', t.narration.upper())[:40]}"


def _txn_id(base: str, n: int) -> str:
    return hashlib.sha1(f"{base}|{n}".encode()).hexdigest()[:16]


def bank_ids(stmt: ParsedStatement, account: str) -> list[str]:
    occurrences: Counter[str] = Counter()
    ids = []
    for t in stmt.txns:
        base = _base_key(account, t)
        ids.append(_txn_id(base, occurrences[base]))
        occurrences[base] += 1
    return ids


def card_ids(stmt: ParsedStatement, account: str, ledger: pd.DataFrame, complete: dict[str, str]) -> list[str]:
    """A row with the same date and amount as one in the ledger is the same purchase, however the file words it, so a
    month can come as a CSV and again as a PDF. The exception are two complete statements of different months: each
    purchase is in only one of them, so the second one is another purchase.

    complete: the last day of each complete statement (with totals that agree), by the ledger's source_file."""
    have: dict[tuple[str, int], list[tuple[str, str]]] = {}
    for r in ledger[ledger["account"] == account].itertuples(index=False):
        have.setdefault((r.date, round((r.credit - r.debit) * 100)), []).append((r.txn_id, r.source_file))
    end = stmt.period_end.isoformat()
    ids: list[str] = []
    for t in stmt.txns:
        rows = have.setdefault((t.date.isoformat(), t.amount), [])
        same = next((i for i, source in rows if i not in ids and not (stmt.verified and complete.get(source, end) != end)), None)
        if same is None:
            same = _txn_id(f"{account}|{t.date.isoformat()}|{t.amount}", len(rows))
            rows.append((same, ""))
        ids.append(same)
    return ids


def statement_frame(stmt: ParsedStatement, account: str, source_file: str, imported_at: str, ids: list[str]) -> pd.DataFrame:
    day_counter: dict = {}
    rows = []
    for t, txn_id in zip(stmt.txns, ids):
        seq = day_counter.get(t.date, 0)
        day_counter[t.date] = seq + 1
        p = parse_card_narration(t.narration, t.amount) if stmt.card else parse_narration(t.narration)
        rows.append({
            "txn_id": txn_id,
            "account": account,
            "date": t.date.isoformat(),
            "day_seq": seq,
            "narration": t.narration,
            "ref_no": t.ref_no,
            "debit": -t.amount / 100 if t.amount < 0 else 0.0,
            "credit": t.amount / 100 if t.amount > 0 else 0.0,
            "balance": t.balance / 100 if t.balance is not None else np.nan,
            "channel": p.channel,
            "counterparty": p.counterparty,
            "counterparty_key": p.key,
            "category": "",
            "category_source": "",
            "note": "",
            "source_file": source_file,
            "imported_at": imported_at,
            "orig_name": p.counterparty,
            "orig_key": p.key,
            "tags": "",
        })
    return coerce(pd.DataFrame(rows, columns=LEDGER_COLUMNS))


@dataclass
class MergeResult:
    added: int = 0
    duplicates: int = 0
    conflict_dates: list[str] = field(default_factory=list)
    reordered_days: int = 0


def merge(ledger: pd.DataFrame, new: pd.DataFrame) -> tuple[pd.DataFrame, MergeResult]:
    """Add rows not already present. For days covered by both, the statement that has the
    complete day decides the intra-day order (needed for the balance continuity check)."""
    if new.empty:
        return ledger, MergeResult()
    dup_mask = new["txn_id"].isin(set(ledger["txn_id"]))
    add = new.loc[~dup_mask].copy()
    led = ledger.copy()
    result = MergeResult(added=len(add), duplicates=int(dup_mask.sum()))
    if not led.empty:
        for (acct, d), grp in new.groupby(["account", "date"], sort=True):
            day_mask = (led["account"] == acct) & (led["date"] == d)
            if not day_mask.any():
                continue
            old_ids = set(led.loc[day_mask, "txn_id"])
            new_ids = set(grp["txn_id"])
            if new_ids >= old_ids:
                if new_ids != old_ids:
                    result.reordered_days += 1
                seq = dict(zip(grp["txn_id"], grp["day_seq"]))
                led.loc[day_mask, "day_seq"] = led.loc[day_mask, "txn_id"].map(seq).astype("int64")
            elif not new_ids <= old_ids:
                result.conflict_dates.append(d)
                start = int(led.loc[day_mask, "day_seq"].max()) + 1
                idx = add.index[(add["account"] == acct) & (add["date"] == d)]
                add.loc[idx, "day_seq"] = np.arange(start, start + len(idx), dtype="int64")
    if led.empty:
        merged = add
    elif add.empty:
        merged = led
    else:
        merged = pd.concat([led, add], ignore_index=True)
    return coerce(merged), result


# --------------------------------------------------------------------------- import log

def load_imports(cfg: Config) -> pd.DataFrame:
    if not cfg.imports_csv.exists():
        return pd.DataFrame({c: pd.Series(dtype="str") for c in IMPORT_COLUMNS})
    df = read_csv_str(cfg.imports_csv)
    for c in IMPORT_COLUMNS:
        if c not in df.columns:
            df[c] = ""
    return df[IMPORT_COLUMNS]


def save_imports(cfg: Config, df: pd.DataFrame) -> None:
    write_csv_atomic(df[IMPORT_COLUMNS], cfg.imports_csv)


def archive_path(cfg: Config, stmt: ParsedStatement, account: str, src: Path) -> Path:
    here = src.resolve()
    if here.is_relative_to(cfg.archive_dir.resolve()) and not here.is_relative_to(cfg.inbox_dir.resolve()):
        return here  # an original, imported again from where it is kept
    start, end = stmt.period_start, stmt.period_end
    folder = cfg.archive_dir / account / str(start.year)
    name = f"{start:%Y-%m-%d} to {end:%Y-%m-%d} - {src.stem}{src.suffix.lower()}"
    dest = folder / name
    n = 2
    while dest.exists():
        dest = folder / f"{start:%Y-%m-%d} to {end:%Y-%m-%d} - {src.stem} ({n}){src.suffix.lower()}"
        n += 1
    return dest
