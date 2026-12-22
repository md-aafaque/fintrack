"""Import pipeline: parse -> verify -> de-duplicate -> categorise -> save -> archive."""

from __future__ import annotations

import shutil
from contextlib import nullcontext
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

from .categorize import categorize_ledger
from .config import Config
from .ledger import (
    IMPORT_COLUMNS,
    archive_path,
    bank_ids,
    card_ids,
    load_imports,
    load_ledger,
    merge,
    save_imports,
    save_ledger,
    statement_frame,
)
from .locking import data_lock
from .parsing import SUPPORTED_SUFFIXES, ParsedStatement, StatementError, parse_statement
from .reconcile import balance_gaps, really_imported
from .util import account_label, is_card, now_iso, sha256_file


@dataclass
class FileResult:
    path: Path
    status: str  # imported | skipped | failed | unverified | dry-run
    message: str = ""
    stmt: ParsedStatement | None = None
    account: str = ""
    added: int = 0
    duplicates: int = 0
    archived_to: Path | None = None
    warnings: list[str] = field(default_factory=list)


def inbox_files(cfg: Config) -> list[Path]:
    if not cfg.inbox_dir.exists():
        return []
    return sorted(p for p in cfg.inbox_dir.iterdir()
                  if p.is_file() and p.suffix.lower() in SUPPORTED_SUFFIXES and not p.name.startswith(("~$", ".")))


def expand(paths: list[Path]) -> list[Path]:
    out: list[Path] = []
    for p in paths:
        if p.is_dir():
            out += sorted(q for q in p.iterdir() if q.is_file() and q.suffix.lower() in SUPPORTED_SUFFIXES)
        else:
            out.append(p)
    return out


def find_account(ledger: pd.DataFrame, stmt: ParsedStatement) -> str:
    """The account to file a statement under: the one that it names. HDFC's text file names none, so its rows are
    compared with the accounts you have at that bank: the same rows, or a balance that carries on, mean that it is
    the same account. Otherwise your data could hold one account twice, under two names."""
    if stmt.card:
        return stmt.account
    names = {n for n in ledger["account"] if n.startswith(f"{stmt.bank}-")}
    if stmt.account_known:  # the only other place it can be is where statements without a number go
        names &= set() if stmt.account in names else {f"{stmt.bank}-MAIN"}
    rows = {(t.date.isoformat(), t.amount, t.balance) for t in stmt.txns if t.balance is not None}
    first, last = stmt.txns[0].date.isoformat(), stmt.txns[-1].date.isoformat()
    matches: dict[str, int] = {}
    for name in sorted(names):
        g = ledger[ledger["account"] == name]
        after = (g["balance"] * 100).round()
        before = after - (g["credit"] * 100).round() + (g["debit"] * 100).round()
        same = len(rows & set(zip(g["date"], after - before, after)))
        comparable = sum(d in set(g["date"]) for d, _, _ in rows)
        # balances on the last day up to this statement, and on the first day from its end on
        ends = after[g["date"] == g["date"][g["date"] <= first].max()]
        begins = before[g["date"] == g["date"][g["date"] >= last].min()]
        carries_on = (stmt.opening_balance and stmt.opening_balance in set(ends)
                      or stmt.closing_balance and stmt.closing_balance in set(begins))
        if same * 2 > comparable or carries_on:
            matches[name] = same
    return max(matches, key=matches.get) if matches else stmt.account


def run_import(cfg: Config, paths: list[Path], *, password: str | None = None, account: str | None = None,
               force: bool = False, dry_run: bool = False, from_inbox: bool = False
               ) -> tuple[list[FileResult], pd.DataFrame]:
    results: list[FileResult] = []
    files: list[tuple[Path, str, ParsedStatement | None]] = []  # None: imported before
    known = set() if force else set(really_imported(load_ledger(cfg), load_imports(cfg))["sha256"])
    seen: set[str] = set()

    for p in paths:
        try:
            digest = sha256_file(p)
        except OSError as exc:
            results.append(FileResult(p, "failed", str(exc)))
            continue
        if digest in seen:
            continue
        seen.add(digest)
        try:
            stmt = None if digest in known else parse_statement(
                p, password, cfg.default_bank, cfg.default_account, card=is_card((account or "").upper()))
        except StatementError as exc:
            results.append(FileResult(p, "failed", str(exc).removeprefix(f"{p.name}: ")))
            continue
        files.append((p, digest, stmt))

    # reading the files took a while, so what is there is only looked up now
    with nullcontext() if dry_run else data_lock(cfg):
        return _add(cfg, files, results, account, force, dry_run, from_inbox)


def _add(cfg: Config, files: list[tuple[Path, str, ParsedStatement | None]], results: list[FileResult],
         account: str | None, force: bool, dry_run: bool, from_inbox: bool) -> tuple[list[FileResult], pd.DataFrame]:
    ledger = load_ledger(cfg)
    imports = load_imports(cfg)
    there = really_imported(ledger, imports)
    known = {} if force else dict(zip(there["sha256"], there["archived_as"]))
    parsed: list[tuple[Path, str, ParsedStatement]] = []
    for p, digest, stmt in files:
        if stmt is not None and digest not in known:
            parsed.append((p, digest, stmt))
            continue
        msg = "already imported"
        if from_inbox and not dry_run and digest in known and (cfg.root / known[digest]).exists():
            p.unlink(missing_ok=True)
            msg += " - identical copy removed from inbox"
        results.append(FileResult(p, "skipped", msg))

    # oldest first, but files without an account number last: they are matched with the others
    parsed.sort(key=lambda x: (not x[2].account_known, x[2].period_start, x[2].period_end))
    complete = {r.archived_as: r.period_end for r in imports.itertuples(index=False) if r.verified == "yes"}
    new_log: list[dict] = []
    moves: list[tuple[Path, Path]] = []
    for p, digest, stmt in parsed:
        acct = (account or find_account(ledger, stmt)).upper()
        res = FileResult(p, "imported", stmt=stmt, account=acct, warnings=list(stmt.warnings))
        if not account and acct != stmt.account:
            res.warnings.append(f"Filed under {account_label(acct)}, because the balances match.")
        elif not account and not stmt.account_known:
            res.warnings.append(f"No account number found in the statement; filed under {account_label(acct)}.")
        if stmt.mismatch and not force:
            res.status = "unverified"
            res.message = (f"{stmt.mismatch[0].upper()}{stmt.mismatch[1:]}, so the file was NOT imported. Re-download it as "
                           "CSV/Excel, or use --force to import anyway.")
            results.append(res)
            continue
        dest = archive_path(cfg, stmt, acct, p)
        rel = dest.relative_to(cfg.root) if dest.is_relative_to(cfg.root) else dest
        ids = card_ids(stmt, acct, ledger, complete) if stmt.card else bank_ids(stmt, acct)
        frame = statement_frame(stmt, acct, rel.as_posix(), now_iso(), ids)
        if stmt.verified:
            complete[rel.as_posix()] = stmt.period_end.isoformat()
        ledger, mr = merge(ledger, frame)
        res.added, res.duplicates, res.archived_to = mr.added, mr.duplicates, dest
        if mr.conflict_dates:
            # A day split across two statements is normal (e.g. a 1 Apr posting printed on the March
            # statement). It only matters if the running balance no longer chains through that day.
            broken = {g.at_date for g in balance_gaps(ledger[ledger["account"] == acct])} & set(mr.conflict_dates)
            if broken:
                res.warnings.append(f"Balances don't reconcile on {', '.join(sorted(broken))}, a day that also "
                                    "appears in another statement; run 'fin check'.")
        if dry_run:
            res.status = "dry-run"
        new_log.append({
            "sha256": digest, "file_name": p.name, "archived_as": rel.as_posix(), "account": acct,
            "period_start": stmt.period_start.isoformat(), "period_end": stmt.period_end.isoformat(),
            "rows": str(len(stmt.txns)), "added": str(mr.added), "duplicates": str(mr.duplicates),
            "opening_balance": "" if stmt.opening_balance is None else f"{stmt.opening_balance / 100:.2f}",
            "closing_balance": "" if stmt.closing_balance is None else f"{stmt.closing_balance / 100:.2f}",
            "verified": "yes" if stmt.verified else "no", "method": stmt.method, "imported_at": now_iso(),
        })
        moves.append((p, dest))
        results.append(res)

    if new_log:
        ledger, _ = categorize_ledger(cfg, ledger)
    if dry_run or not new_log:
        return results, ledger

    save_ledger(cfg, ledger)
    log = pd.DataFrame(new_log, columns=IMPORT_COLUMNS)
    save_imports(cfg, log if imports.empty else pd.concat([imports, log], ignore_index=True))
    for src, dest in moves:
        if dest == src.resolve():
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        if from_inbox:
            shutil.move(str(src), str(dest))
        else:
            shutil.copy2(src, dest)
    return results, ledger
