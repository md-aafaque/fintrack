"""Import pipeline: parse -> verify -> de-duplicate -> categorise -> save -> archive."""

from __future__ import annotations

import shutil
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

from .categorize import categorize_ledger
from .config import Config
from .ledger import (
    IMPORT_COLUMNS,
    archive_path,
    load_imports,
    load_ledger,
    merge,
    save_imports,
    save_ledger,
    statement_frame,
)
from .parsing import SUPPORTED_SUFFIXES, ParsedStatement, StatementError, parse_statement
from .reconcile import balance_gaps
from .util import now_iso, sha256_file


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


def run_import(cfg: Config, paths: list[Path], *, password: str | None = None, account: str | None = None,
               force: bool = False, dry_run: bool = False, from_inbox: bool = False
               ) -> tuple[list[FileResult], pd.DataFrame]:
    ledger = load_ledger(cfg)
    imports = load_imports(cfg)
    known = dict(zip(imports["sha256"], imports["archived_as"]))
    results: list[FileResult] = []
    parsed: list[tuple[Path, ParsedStatement]] = []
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
        if digest in known and not force:
            msg = "already imported"
            archived = cfg.root / known[digest]
            if from_inbox and not dry_run and archived.exists():
                p.unlink()
                msg += " - identical copy removed from inbox"
            results.append(FileResult(p, "skipped", msg))
            continue
        try:
            stmt = parse_statement(p, password, cfg.default_bank, cfg.default_account)
        except StatementError as exc:
            results.append(FileResult(p, "failed", str(exc)))
            continue
        parsed.append((p, stmt))

    parsed.sort(key=lambda x: (x[1].period_start, x[1].period_end))  # oldest first
    new_log: list[dict] = []
    moves: list[tuple[Path, Path]] = []
    for p, stmt in parsed:
        acct = (account or stmt.account).upper()
        res = FileResult(p, "imported", stmt=stmt, account=acct, warnings=list(stmt.warnings))
        if stmt.has_balance and stmt.chain_breaks and not force:
            res.status = "unverified"
            res.message = (f"{len(stmt.chain_breaks)} row(s) do not reconcile with the running balance, so the file "
                           "was NOT imported. Re-download it as CSV/Excel, or use --force to import anyway.")
            results.append(res)
            continue
        dest = archive_path(cfg, stmt, acct, p)
        rel = dest.relative_to(cfg.root) if dest.is_relative_to(cfg.root) else dest
        frame = statement_frame(stmt, acct, rel.as_posix(), now_iso())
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
            "sha256": sha256_file(p), "file_name": p.name, "archived_as": rel.as_posix(), "account": acct,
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
        dest.parent.mkdir(parents=True, exist_ok=True)
        if from_inbox:
            shutil.move(str(src), str(dest))
        else:
            shutil.copy2(src, dest)
    return results, ledger
