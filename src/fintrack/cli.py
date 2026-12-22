"""Command line:  fin <command>     (fin --help lists everything)."""

from __future__ import annotations

import argparse
import difflib
import getpass
import os
import platform
import re
import shutil
import subprocess
import sys
import traceback
from datetime import date, datetime
from pathlib import Path

import pandas as pd
from rich import box
from rich.console import Console
from rich.progress import BarColumn, Progress, TextColumn, TimeElapsedColumn
from rich.table import Table

from . import __version__
from . import analytics as an
from .categorize import (
    UNCATEGORIZED,
    Category,
    default_categories_frame,
    default_rules_frame,
    llm_queue,
    load_categories,
    load_merchants,
    load_overrides,
    recategorize,
    review_queue,
    save_ai_labels,
    save_merchants,
    save_overrides,
    suggest_with_llm,
    upsert_merchants,
    CATEGORY_COLUMNS,
    MERCHANT_COLUMNS,
    OVERRIDE_COLUMNS,
    RULE_COLUMNS,
)
from .config import CONFIG_NAME, Config, find_root, load_config
from .defaults import DEFAULT_CONFIG_TOML
from .importer import expand, inbox_files, run_import
from .ledger import load_imports, load_ledger
from .llm import LLMError, LLMUnavailable, Ollama, find_ollama, install_hint, ollama_incomplete
from .locking import data_lock
from .narration import name_key
from .parsing import StatementError
from .printing import PrintError
from .reconcile import balance_gaps, coverage, missing_statements, unchecked, what_was_checked
from .scheduler import SchedulerError, logged
from .util import FileLockedError, account_label, fmt_date, fmt_inr, write_csv_atomic


# --------------------------------------------------------------------------- helpers

def _money(x: float, signed: bool = False) -> str:
    return fmt_inr(x, signed=signed)


class _Console(Console):
    """Rich takes the "[oct]" of "statement [oct].pdf" for a style and leaves it out, and turns ":tea:" into a picture.
    Here only our own styles count, so files, narrations and paths are printed as they are."""

    STYLES = {"[bold]", "[cyan]", "[green]", "[red]", "[yellow]", "[/]"}

    def __init__(self, **options):
        super().__init__(highlight=False, emoji=False, **options)

    def render_str(self, text: str, *, markup: bool | None = None, **options):
        if markup is not False:  # a tag after a backslash is plain text to Rich, and two of them are one backslash
            text = re.sub(r"(\\*)(\[[a-z#/@][^[]*?])", lambda m: m[1] * 2 + ("" if m[2] in self.STYLES else "\\") + m[2], text)
        return super().render_str(text, markup=markup, **options)


def _today() -> date:
    return date.today()


def _open_file(path: Path) -> bool:
    """Open a file in the system's default app; False if there is no way to."""
    if sys.platform == "win32":
        os.startfile(path)  # noqa: S606
        return True
    opener = shutil.which("open" if sys.platform == "darwin" else "xdg-open")
    if opener is None:
        return False
    subprocess.Popen([opener, str(path)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)
    return True


def _load(cfg: Config):
    ledger = load_ledger(cfg)
    cats, warnings = load_categories(cfg)
    edf = an.enrich(ledger, cats, cfg.report.fy_start_month) if not ledger.empty else None
    return ledger, edf, cats, warnings


def _data_bounds(edf: pd.DataFrame, cfg: Config) -> tuple[date, date]:
    cov = coverage(edf, load_imports(cfg))
    return min(iv[0][0] for iv in cov.values()), max(iv[-1][1] for iv in cov.values())


def _period(spec: str | None, edf: pd.DataFrame, cfg: Config) -> an.Period:
    if spec:
        return an.parse_period(spec, _today(), cfg.report.fy_start_month)
    last = an.last_day(edf)
    return an.month_period(last.year, last.month)


def _resolve_category(name: str, cats: dict[str, Category]) -> str:
    low = name.strip().lower()
    for c in cats:
        if c.lower() == low:
            return c
    hits = [c for c in cats if c.lower().startswith(low)] or [c for c in cats if low in c.lower()]
    if len(hits) == 1:
        return hits[0]
    choices = ", ".join(hits or cats)
    raise ValueError(f"'{name}' is not a single category. Choose one of: {choices}")


def _need_data(ledger: pd.DataFrame, con: Console) -> bool:
    if ledger.empty:
        con.print("No transactions yet. Put statements in the [bold]inbox[/] folder and run [bold]fin import[/] "
                  "(or try [bold]fin demo[/] to see a sample).")
        return False
    return True


def _llm_label(cfg: Config, con: Console, ledger: pd.DataFrame, retry: bool = False) -> pd.DataFrame:
    """Ask the local model about merchants nobody has labelled yet; saves after every batch."""
    queue = llm_queue(ledger, load_merchants(cfg), retry=retry)
    if queue.empty:
        return ledger
    client = Ollama(cfg.llm)
    try:
        with con.status("Starting the local AI model..."):
            client.ensure_ready()
    except LLMUnavailable as exc:
        con.print(f"[yellow]Local AI not available:[/] {exc}")
        con.print(f"  {len(queue)} merchant(s) stay with rules/heuristics for now; run [bold]fin categorize[/] later.")
        return ledger
    cats, _ = load_categories(cfg)
    labelled = 0

    def on_batch(entries, done, total):
        nonlocal labelled
        save_ai_labels(cfg, entries)
        labelled += len(entries)
        progress.update(task, completed=done)

    with Progress(TextColumn("{task.description}"), BarColumn(), TextColumn("{task.completed}/{task.total}"),
                  TimeElapsedColumn(), console=con, transient=True) as progress:
        task = progress.add_task(f"Labelling merchants with {client.model}", total=len(queue))
        try:
            suggest_with_llm(client, cats, queue, cfg.llm.batch_size, on_batch=on_batch)
        except LLMError as exc:
            con.print(f"[yellow]The local AI stopped early:[/] {exc}")
    ledger, _ = recategorize(cfg)
    con.print(f"Local AI labelled {labelled} of {len(queue)} new merchant(s) "
              f"(saved in {cfg.merchants_csv.name}; review with [bold]fin review[/]).")
    return ledger


def _gap_lines(edf: pd.DataFrame, cfg: Config) -> list[str]:
    lines = [f"[red]Missing statement[/] for {account_label(acct)}: {fmt_date(a)} to {fmt_date(b)}"
             for acct, a, b in missing_statements(edf, load_imports(cfg))]
    for g in balance_gaps(edf):
        where = f"on {fmt_date(g.at_date)}" if g.same_day else f"between {fmt_date(g.after_date)} and {fmt_date(g.at_date)}"
        lines.append(f"[red]Balance does not continue[/] {where} for {account_label(g.account)} "
                     f"({_money(g.missing_net, signed=True)} unaccounted)")
    return lines


# --------------------------------------------------------------------------- commands

def cmd_init(cfg: Config, args, con: Console) -> int:
    created = []
    for d in (cfg.data_dir, cfg.inbox_dir, cfg.archive_dir, cfg.reports_dir):
        if not d.exists():
            d.mkdir(parents=True)
            created.append(d)
    cfg_path = cfg.root / CONFIG_NAME
    if not cfg_path.exists():
        cfg_path.write_text(DEFAULT_CONFIG_TOML, encoding="utf-8")
        created.append(cfg_path)
    starters = [
        (cfg.categories_csv, default_categories_frame()),
        (cfg.rules_csv, default_rules_frame()),
        (cfg.merchants_csv, pd.DataFrame(columns=MERCHANT_COLUMNS)),
        (cfg.overrides_csv, pd.DataFrame(columns=OVERRIDE_COLUMNS)),
        (cfg.budgets_csv, pd.DataFrame(columns=["category", "monthly_budget"])),
    ]
    for path, frame in starters:
        if not path.exists():
            write_csv_atomic(frame, path)
            created.append(path)
    if not getattr(args, "quiet", False):
        for p in created:
            con.print(f"  created {p.relative_to(cfg.root) if p.is_relative_to(cfg.root) else p}")
        con.print(f"Ready. Put your bank statements (PDF, Excel or CSV) in [bold]{cfg.inbox_dir}[/] and run "
                  "[bold]fin import[/].")
    return 0


def cmd_import(cfg: Config, args, con: Console) -> int:
    from_inbox = not args.files
    paths = inbox_files(cfg) if from_inbox else expand([Path(p) for p in args.files])
    if not paths:
        con.print(f"Nothing to import - the inbox ({cfg.inbox_dir}) is empty.")
        return 0
    password = args.password
    with con.status(f"Reading {len(paths)} statement(s)..."):
        results, ledger = run_import(cfg, paths, password=password, account=args.account, force=args.force,
                                     dry_run=args.dry_run, from_inbox=from_inbox)
    locked = [r for r in results if r.status == "failed" and "password" in r.message.lower()]
    if locked and not password and sys.stdin and sys.stdin.isatty():  # a scheduled job may have none
        password = getpass.getpass(f"{len(locked)} PDF(s) are password-protected. Password (input hidden): ")
        if password:
            with con.status("Retrying with the password..."):
                retry, ledger = run_import(cfg, [r.path for r in locked], password=password, account=args.account,
                                           force=args.force, dry_run=args.dry_run, from_inbox=from_inbox)
            results = [r for r in results if r not in locked] + retry

    def check_text(s) -> str:
        if s.verified:
            return f"[green]{s.checked_with} verified[/]"
        if s.mismatch:
            return "[red]doesn't add up[/]" if s.card else f"[red]{len(s.chain_breaks)} mismatch(es)[/]"
        return "[yellow]no totals[/]" if s.card else "[yellow]no balance column[/]"

    if con.width >= 100:
        table = Table(box=box.SIMPLE_HEAD, show_edge=False)
        for col, just in [("File", "left"), ("Account", "left"), ("Period", "left"), ("Rows", "right"),
                          ("New", "right"), ("Dupes", "right"), ("Check", "left")]:
            table.add_column(col, justify=just)
        for r in results:
            s = r.stmt
            if s is not None:
                table.add_row(r.path.name, account_label(r.account),
                              f"{fmt_date(s.period_start)} - {fmt_date(s.period_end)}",
                              str(len(s.txns)), str(r.added), str(r.duplicates), check_text(s))
            else:
                table.add_row(r.path.name, "", "", "", "", "", f"[yellow]{r.status}[/]")
        con.print(table)
    else:  # narrow window: one readable block per file instead of a crushed table
        for r in results:
            s = r.stmt
            con.print(f"[bold]{r.path.name}[/]")
            if s is not None:
                con.print(f"  {account_label(r.account)} · {fmt_date(s.period_start)} – {fmt_date(s.period_end)}")
                con.print(f"  {len(s.txns)} rows: {r.added} new, {r.duplicates} already had · {check_text(s)}")
            else:
                con.print(f"  [yellow]{r.status}[/]")
    for r in results:
        for w in ([r.message] if r.message else []) + r.warnings:
            colour = "red" if r.status in ("failed", "unverified") else "yellow"
            con.print(f"[{colour}]{r.path.name}:[/] {w}")
        if r.status == "unverified" and r.stmt is not None:
            for i in r.stmt.chain_breaks[:3]:
                t = r.stmt.txns[i]
                con.print(f"    row {i + 1}: {t.date} {t.narration[:50]!r} amount {t.amount / 100:,.2f} "
                          f"balance {t.balance / 100 if t.balance is not None else 0:,.2f}")
    added = sum(r.added for r in results)
    if args.dry_run:
        con.print(f"Dry run: {added} new transaction(s) would be added. Nothing was saved.")
        return 0
    if added and not args.no_llm:
        ledger = _llm_label(cfg, con, ledger)
    if added:
        edf = an.enrich(ledger, load_categories(cfg)[0], cfg.report.fy_start_month)
        unc = edf[edf["category"] == UNCATEGORIZED]
        con.print(f"\nAdded {added} transaction(s). Ledger now holds {len(ledger):,} "
                  f"from {fmt_date(ledger['date'].min())} to {fmt_date(ledger['date'].max())}.")
        if len(unc):
            con.print(f"{len(unc)} transaction(s) ({_money(unc['debit'].sum())} out) are uncategorised - "
                      "run [bold]fin review[/] to label the biggest ones.")
        for line in _gap_lines(edf, cfg):
            con.print(line)
        if not getattr(args, "scheduled", False):
            con.print("Next: [bold]fin report[/]  |  [bold]fin summary[/]  |  [bold]fin ask \"...\"[/]")
    return 1 if any(r.status in ("failed", "unverified") for r in results) else 0


def cmd_categorize(cfg: Config, args, con: Console) -> int:
    ledger, _, _, warnings = _load(cfg)
    for w in warnings:
        con.print(f"[yellow]{w}[/]")
    if not _need_data(ledger, con):
        return 0
    ledger, rule_warnings = recategorize(cfg)
    for w in rule_warnings:
        con.print(f"[yellow]{w}[/]")
    if not args.no_llm:
        ledger = _llm_label(cfg, con, ledger, retry=args.retry_llm)
    counts = ledger["category_source"].value_counts()
    names = {"rule": "rules", "user": "your merchant labels", "override": "your corrections", "owner": "your name",
             "llm": "local AI", "heuristic": "person-name heuristic", "none": "uncategorised"}
    con.print("Categorised " + ", ".join(f"{counts[k]} by {names.get(k, k)}" for k in counts.index) + ".")
    return 0


def cmd_review(cfg: Config, args, con: Console) -> int:
    ledger, _, cats, _ = _load(cfg)
    if not _need_data(ledger, con):
        return 0
    queue = review_queue(ledger, load_merchants(cfg), args.limit)
    if queue.empty:
        con.print("Nothing needs review - every merchant has a confident label.")
        return 0
    names = list(cats)
    grid = Table.grid(padding=(0, 2))
    cols = 3
    for i in range(0, len(names), cols):
        grid.add_row(*[f"[bold]{j + 1:>2}[/] {names[j]}" for j in range(i, min(i + cols, len(names)))])
    if not sys.stdin.isatty():
        con.print("Review needs an interactive terminal. Top items:")
        for r in queue.itertuples(index=False):
            con.print(f"  {r.name}: {r.category} ({r.source}) - {_money(r.out_total)} out, {_money(r.in_total)} in")
        con.print("Label one with: fin label \"NAME\" \"Category\"")
        return 0
    con.print(grid)
    con.print("\nFor each payee: type a category number, Enter to confirm the current one, s to skip, q to quit.\n")
    entries = []
    for n, r in enumerate(queue.itertuples(index=False), 1):
        rows = ledger[ledger["counterparty_key"] == r.counterparty_key].sort_values("date", ascending=False)
        con.print(f"[bold]{n}/{len(queue)}  {r.name}[/]  - {r.n} txn(s), {_money(r.out_total)} out, "
                  f"{_money(r.in_total)} in   now: [cyan]{r.category}[/] ({r.source})")
        for t in rows.head(3).itertuples(index=False):
            amt = t.credit - t.debit
            con.print(f"     {t.date}  {_money(amt, signed=True):>12}  {t.narration[:60]}", style="dim")
        ans = con.input("   category> ").strip().lower()
        if ans == "q":
            break
        if ans == "s":
            continue
        if ans == "":
            cat = r.category
        elif ans.isdigit() and 1 <= int(ans) <= len(names):
            cat = names[int(ans) - 1]
        else:
            try:
                cat = _resolve_category(ans, cats)
            except ValueError as exc:
                con.print(f"   [yellow]{exc}[/] - skipped")
                continue
        entries.append({"key": r.counterparty_key, "name": r.name, "category": cat, "source": "user",
                        "confidence": "1.00", "example": rows["narration"].iat[0][:90]})
        con.print(f"   -> {cat}")
    if entries:
        with data_lock(cfg):
            save_merchants(cfg, upsert_merchants(load_merchants(cfg), entries))
            recategorize(cfg)
        con.print(f"Saved {len(entries)} label(s). They apply to past and future statements.")
    return 0


def cmd_label(cfg: Config, args, con: Console) -> int:
    ledger, _, cats, _ = _load(cfg)
    if not _need_data(ledger, con):
        return 0
    category = _resolve_category(args.category, cats)
    key = name_key(args.name)
    names = ledger.groupby("counterparty_key")["counterparty"].agg(lambda s: s.mode().iat[0])
    matches = [key] if key in names.index else [k for k in names.index if key and key in k]
    if not matches:
        close = difflib.get_close_matches(args.name.upper(), list(names.values), n=5, cutoff=0.5)
        con.print(f"No payee matches '{args.name}'." + (f" Did you mean: {', '.join(close)}?" if close else ""))
        return 1
    if len(matches) > 1 and not args.all:
        con.print(f"'{args.name}' matches {len(matches)} payees: {', '.join(names[k] for k in matches[:12])}")
        con.print("Use the exact name, or add --all to label every one of them.")
        return 1
    entries = [{"key": k, "name": names[k], "category": category, "source": "user", "confidence": "1.00",
                "example": ledger.loc[ledger["counterparty_key"] == k, "narration"].iat[0][:90]} for k in matches]
    with data_lock(cfg):
        save_merchants(cfg, upsert_merchants(load_merchants(cfg), entries))
        ledger, _ = recategorize(cfg)
    n = int(ledger["counterparty_key"].isin(matches).sum())
    con.print(f"Labelled {', '.join(names[k] for k in matches)} as [bold]{category}[/] ({n} transaction(s)).")
    return 0


def cmd_set(cfg: Config, args, con: Console) -> int:
    ledger, _, cats, _ = _load(cfg)
    if not _need_data(ledger, con):
        return 0
    if len(args.txn_id) < 6:
        raise ValueError("Give at least the first 6 characters of the transaction id (see 'fin txns').")
    hits = ledger[ledger["txn_id"].str.startswith(args.txn_id)]
    if len(hits) != 1:
        con.print(f"{len(hits)} transactions match '{args.txn_id}'.")
        return 1
    category = _resolve_category(args.category, cats)
    tid = hits["txn_id"].iat[0]
    with data_lock(cfg):
        ov = load_overrides(cfg)
        ov = ov[ov["txn_id"] != tid]
        ov = pd.concat([ov, pd.DataFrame([{"txn_id": tid, "category": category, "note": args.note or ""}])],
                       ignore_index=True)
        save_overrides(cfg, ov)
        recategorize(cfg)
    t = hits.iloc[0]
    con.print(f"{t['date']} {t['narration'][:50]} -> [bold]{category}[/]")
    return 0


def cmd_txns(cfg: Config, args, con: Console) -> int:
    ledger, edf, cats, _ = _load(cfg)
    if not _need_data(ledger, con):
        return 0
    rows = edf
    if args.period:
        p = an.parse_period(args.period, _today(), cfg.report.fy_start_month)
        rows = an.rows_between(rows, p.start, p.end)
    if args.category:
        rows = rows[rows["category"] == _resolve_category(args.category, cats)]
    if args.uncategorized:
        rows = rows[rows["category"] == UNCATEGORIZED]
    if args.search:
        s = args.search.upper()
        rows = rows[rows["narration"].str.upper().str.contains(s, regex=False)
                    | rows["counterparty"].str.contains(s, regex=False)]
    rows = rows.sort_values(["date", "day_seq"], ascending=False).head(args.limit)
    several = edf["account"].nunique() > 1
    table = Table(box=box.SIMPLE_HEAD, show_edge=False)
    for col, just in [("Date", "left"), ("Amount", "right"), ("Payee", "left"), ("Category", "left"),
                      *([("Account", "left")] if several else []), ("Id", "left")]:
        table.add_column(col, justify=just, no_wrap=col == "Account")
    for r in rows.itertuples(index=False):
        amt = _money(r.amount, signed=True)
        table.add_row(r.date, f"[green]{amt}[/]" if r.amount > 0 else amt, (r.counterparty or r.narration)[:34],
                      r.category, *([account_label(r.account)] if several else []), r.txn_id[:8])
    con.print(table)
    con.print(f"{len(rows)} shown. Fix one with: fin set <id> \"Category\"", style="dim")
    return 0


def cmd_summary(cfg: Config, args, con: Console) -> int:
    ledger, edf, cats, _ = _load(cfg)
    if not _need_data(ledger, con):
        return 0
    period = _period(args.period, edf, cfg)
    ds, de = _data_bounds(edf, cfg)
    cmp = an.compare(edf, period, ds, de)
    cur, prev = cmp.cur, cmp.prev
    con.print(f"[bold]{period.label}[/]  {fmt_date(cmp.start)} - {fmt_date(cmp.end)}"
              + ("  [yellow](partial)[/]" if cmp.partial else ""))

    def delta(c, p, good_up):
        ch = an.change(c, p) if p is not None else None
        if ch is None:
            return ""
        colour = "green" if (ch > 0) == good_up else "red"
        return f"[{colour}]{ch * 100:+.0f}%[/] vs {cmp.prev_label}"

    t = Table.grid(padding=(0, 3))
    t.add_row("Money in", _money(cur.income), delta(cur.income, prev.income if prev else None, True))
    t.add_row("Spent", _money(cur.spend), delta(cur.spend, prev.spend if prev else None, False))
    t.add_row("Saved", _money(cur.net), f"{cur.rate * 100:.0f}% of money in" if cur.rate is not None else "")
    t.add_row("Invested", _money(cur.invest), "")
    con.print(t)
    ct = Table(box=box.SIMPLE_HEAD, show_edge=False)
    for col, just in [("Category", "left"), ("Spent", "right"), ("Share", "right"), ("Change", "right")]:
        ct.add_column(col, justify=just)
    for cat, amt in cur.by_category.items():
        pv = float(prev.by_category.get(cat, 0.0)) if prev is not None else None
        ch = an.change(amt, pv) if pv is not None else None
        ct.add_row(cat, _money(amt), f"{amt / cur.spend * 100:.0f}%" if cur.spend > 0 and amt > 0 else "",
                   f"{ch * 100:+.0f}%" if ch is not None else "")
    con.print(ct)
    rec = an.recurring(edf, cmp.end)
    budgets = an.budget_table(cur, an.load_budgets(cfg.budgets_csv))
    for line in an.insights(cmp, edf, rec, budgets, cfg.insights.spike_ratio, cfg.insights.spike_min_amount):
        con.print(f" • {line}")
    return 0


def cmd_ui(cfg: Config, args, con: Console) -> int:
    from .server import serve

    serve(cfg, port=args.port, phone=args.phone, open_browser=not args.no_browser, console=con)
    return 0


def cmd_report(cfg: Config, args, con: Console) -> int:
    from .printing import make_pdf

    ledger, edf, cats, _ = _load(cfg)
    if not _need_data(ledger, con):
        return 0
    specs = args.period or [None]
    last = None
    for spec in specs:
        period = _period(spec, edf, cfg)
        with con.status(f"Building report for {period.label}..."):
            last = make_pdf(cfg, edf, cats, period, load_imports(cfg), _today(), layout=args.layout, basic=args.basic)
        con.print(f"Report: [bold]{last}[/]")
    if "onedrive" in str(cfg.reports_dir).lower():
        con.print("Reports are saved in OneDrive: open the OneDrive app on your phone to read them.", style="dim")
    if args.open and last is not None and not _open_file(last):
        con.print("[yellow]Couldn't open it automatically:[/] this system has no xdg-open.")
    return 0


def cmd_schedule(cfg: Config, args, con: Console) -> int:
    from . import monthly, scheduler

    if args.action == "run":
        return _monthly_run(cfg, con)
    if args.action == "off":
        con.print("Turned off." if scheduler.turn_off(cfg) else "It was off already.")
        return 0
    if args.action == "on":
        scheduler.turn_on(cfg, args.at)
    at = scheduler.runs_at(cfg)
    if at:
        con.print(f"[bold]The monthly report is on.[/] Every day at {at}, or later if the computer was off, fintrack imports "
                  "the inbox and makes last month's report once every account has its statement for it.")
    else:
        con.print("The monthly report is off. To have it made by itself: [bold]fin schedule on[/]")
    last = scheduler.last_run(cfg)
    if last:
        con.print(f"Last run: {fmt_date(last[0].date())} at {last[0]:%H:%M}")
        for line in last[1].splitlines():
            con.print(f"  {line}", style="dim", markup=False, soft_wrap=True)
    ledger, edf, _, _ = _load(cfg)
    if at and not ledger.empty:
        for month in monthly.recent_months(cfg, edf, load_imports(cfg), _today()):
            con.print(_month_line(month))
            if month.ready and not month.made:
                con.print("To have it now: [bold]fin schedule run[/]")
    return 0


def _month_line(month) -> str:
    accounts = " and ".join(account_label(a) for a in month.waiting_for)
    if not month.ready:
        limit = f", until {fmt_date(month.until)} at most" if month.until else ""
        return f"{month.period.label}: waiting for the statement of {accounts}{limit}."
    made = f"the report was made on {fmt_date(date.fromisoformat(month.made))}" if month.made else "the next run makes the report"
    return f"{month.period.label}: {made}{f', without the statement of {accounts}' if accounts else ''}."


def _monthly_run(cfg: Config, con: Console) -> int:
    from . import monthly

    rc = 0
    news = bool(inbox_files(cfg))
    if news:
        rc = cmd_import(cfg, build_parser().parse_args(["import"], argparse.Namespace(scheduled=True)), con)
    ledger, edf, cats, _ = _load(cfg)
    if not _need_data(ledger, con):
        return rc
    imports = load_imports(cfg)
    for path in monthly.make_due(cfg, edf, cats, imports, _today()):
        con.print(f"Report: [bold]{path}[/]")
        news = True
    if not news:
        con.print("Nothing new.")
    for month in monthly.recent_months(cfg, edf, imports, _today()):
        if month.waiting_for:
            con.print(_month_line(month))
    return rc


def cmd_ask(cfg: Config, args, con: Console) -> int:
    from .ask import Asker, display_frame

    ledger, edf, cats, _ = _load(cfg)
    if not _need_data(ledger, con):
        return 0
    client = Ollama(cfg.llm)
    with con.status("Starting the local AI model..."):
        client.ensure_ready()
    asker = Asker(client, edf, cats, _today(), cfg.report.fy_start_month)

    def answer(question: str) -> None:
        with con.status(f"Thinking ({client.model}, on this computer)..."):
            ans = asker.ask(question, phrase=not args.no_summary)
        if ans.text:
            con.print(f"\n{ans.text}\n")
        if not ans.result.empty and (len(ans.result) * len(ans.result.columns) > 1 or not ans.text):
            shown = display_frame(ans.result).head(30)
            t = Table(box=box.SIMPLE_HEAD, show_edge=False)
            for col in shown.columns:
                t.add_column(str(col).replace("change_pct", "Change"),
                             justify="right" if col != shown.columns[0] else "left")
            for row in shown.itertuples(index=False):
                t.add_row(*[str(v) for v in row])
            con.print(t)
        elif ans.result.empty and not ans.text:
            con.print("No matching transactions.")
        if ans.mode == "structured" and ans.spec is not None:
            con.print(f"Understood as: {ans.spec.describe()}", style="dim")
        else:
            con.print("[yellow]Free-form query written by the AI - check the SQL below.[/]")
        if args.show_sql or ans.mode == "sql":
            con.print(f"SQL: {ans.sql}", style="dim")

    if args.question:
        answer(" ".join(args.question))
        return 0
    con.print("Ask about your money (empty line to quit). Examples: 'How much did I spend on food last month?', "
              "'Compare my spending this year with last year', 'Top 5 payees in 2026'.", style="dim")
    while True:
        try:
            q = con.input("[bold]? [/]").strip()
        except EOFError:
            break
        if not q:
            break
        try:
            answer(q)
        except (LLMError, ValueError) as exc:
            con.print(f"[yellow]{exc}[/]")
    return 0


def cmd_sql(cfg: Config, args, con: Console) -> int:
    from .ask import build_db, display_frame, run_sql

    ledger, edf, _, _ = _load(cfg)
    if not _need_data(ledger, con):
        return 0
    df = display_frame(run_sql(build_db(edf), args.query))
    t = Table(box=box.SIMPLE_HEAD, show_edge=False)
    for col in df.columns:
        t.add_column(str(col))
    for row in df.head(200).itertuples(index=False):
        t.add_row(*[str(v) for v in row])
    con.print(t)
    return 0


def cmd_check(cfg: Config, args, con: Console) -> int:
    ledger, edf, _, warnings = _load(cfg)
    if not _need_data(ledger, con):
        return 0
    problems = 0
    for w in warnings:
        con.print(f"[yellow]{w}[/]")
    dup = int(ledger["txn_id"].duplicated().sum())
    if dup:
        problems += 1
        con.print(f"[red]{dup} duplicate transaction id(s) in the ledger.[/]")
    imports = load_imports(cfg)
    for acct, ivs in coverage(edf, imports).items():
        spans = ", ".join(f"{fmt_date(a)} - {fmt_date(b)}" for a, b in ivs)
        con.print(f"{account_label(acct)}: statements cover {spans}")
    lines = _gap_lines(edf, cfg)
    for line in lines:
        con.print(line)
    problems += len(lines)
    loose = unchecked(imports)
    for acct in loose:
        con.print(f"[yellow]Not checked[/]: a statement of {account_label(acct)} has nothing to check its amounts against.")
    unc = edf[edf["category"] == UNCATEGORIZED]
    con.print(f"{len(ledger):,} transactions; {len(unc)} uncategorised ({_money(unc['debit'].sum())} out).")
    if not problems:
        con.print("[green]All good:[/] no duplicates, no missing periods" + (
            f", and {what_was_checked(edf)}." if not loose else "."))
    return 1 if problems else 0


def cmd_status(cfg: Config, args, con: Console) -> int:
    con.print(f"[bold]fintrack {__version__}[/]  {cfg.root}")
    ledger = load_ledger(cfg)
    if ledger.empty:
        con.print("No transactions yet.")
    else:
        accts = ", ".join(account_label(a) for a in sorted(ledger["account"].unique()))
        con.print(f"{len(ledger):,} transactions ({accts}) from {fmt_date(ledger['date'].min())} "
                  f"to {fmt_date(ledger['date'].max())}")
        imports = load_imports(cfg)
        if not imports.empty:
            con.print(f"{len(imports)} statement file(s) imported; last on {imports['imported_at'].max()[:10]}")
        cats, _ = load_categories(cfg)
        edf = an.enrich(ledger, cats, cfg.report.fy_start_month)
        lines = _gap_lines(edf, cfg)
        con.print("[green]Balances reconcile, no missing periods.[/]" if not lines else f"[red]{len(lines)} integrity "
                  "issue(s)[/] - run fin check")
    waiting = inbox_files(cfg)
    if waiting:
        con.print(f"[bold]{len(waiting)} file(s) waiting in the inbox[/] - run: fin import")
    client = Ollama(cfg.llm)
    if not cfg.llm.enabled:
        con.print("Local AI: disabled in config.toml")
    elif not find_ollama():
        con.print("Local AI: Ollama not installed (optional) - see README")
    elif ollama_incomplete(find_ollama()) and not client.is_up():
        con.print(f"Local AI: [yellow]Ollama install is incomplete[/] (runtime missing) - reinstall it from {install_hint()}")
    elif client.is_up():
        try:
            ok = client.has_model()
        except LLMError:
            ok = False
        con.print(f"Local AI: running, model {cfg.llm.model} " + ("ready" if ok else f"missing - ollama pull {cfg.llm.model}"))
    else:
        con.print("Local AI: installed, starts automatically when needed")
    con.print("\nCommands: import, review, report, summary, ask, txns, check, doctor, demo  (fin <command> --help)",
              style="dim")
    return 0


def cmd_categories(cfg: Config, args, con: Console) -> int:
    ledger, edf, cats, warnings = _load(cfg)
    t = Table(box=box.SIMPLE_HEAD, show_edge=False)
    for col, just in [("Category", "left"), ("Kind", "left"), ("Txns", "right"), ("Out", "right"), ("In", "right")]:
        t.add_column(col, justify=just)
    for name, c in cats.items():
        rows = edf[edf["category"] == name] if edf is not None else pd.DataFrame(columns=["debit", "credit"])
        t.add_row(name, c.kind, str(len(rows)), _money(rows["debit"].sum()) if len(rows) else "",
                  _money(rows["credit"].sum()) if len(rows) else "")
    con.print(t)
    con.print(f"Edit {cfg.categories_csv} to add or rename categories.", style="dim")
    return 0


def cmd_doctor(cfg: Config, args, con: Console) -> int:
    from .fonts import font_set
    from .printing import find_browser, no_browser_message

    con.print(f"Python {platform.python_version()} ({sys.executable})")
    for mod in ("pandas", "pdfplumber", "openpyxl", "xlrd", "matplotlib", "reportlab", "rich"):
        try:
            m = __import__(mod)
            con.print(f"  {mod} {getattr(m, '__version__', '?')}")
        except ImportError:
            con.print(f"  [red]{mod} missing[/] - run {'setup.bat' if os.name == 'nt' else './setup.sh'}")
    fs = font_set()
    con.print(f"Report font: {Path(fs.regular).name} (rupee sign {'ok' if fs.rupee == '₹' else 'missing - using Rs'})")
    con.print(f"PDF printing: {find_browser() or no_browser_message()}")
    con.print(f"Project: {cfg.root}")
    if "onedrive" in str(cfg.data_dir).lower():
        con.print("[yellow]Note:[/] your data folder is inside OneDrive, so statements and transactions.csv are "
                  "synced to Microsoft's cloud (handy as a backup, and reports reach your phone). To keep raw data "
                  "local only, set [paths] data_dir and archive_dir in config.toml to a folder outside OneDrive.")
    exe = find_ollama()
    con.print(f"Ollama: {exe or 'not installed (optional)'}")
    if exe:
        client = Ollama(cfg.llm)
        try:
            client.ensure_ready()
            con.print(f"  model {cfg.llm.model}: ready")
        except LLMUnavailable as exc:
            con.print(f"  [yellow]{exc}[/]")
    return 0


def cmd_demo(cfg: Config, args, con: Console) -> int:
    from . import live_demo

    root = Path(args.dir).resolve() if args.dir else cfg.root / "demo"
    if args.reset and root.exists():
        live_demo.check_disposable(root)
        for sub in ("data", "inbox", "statements", "reports"):
            shutil.rmtree(root / sub, ignore_errors=True)
        (root / live_demo.SEAL).unlink(missing_ok=True)
    elif root.exists() and any(root.iterdir()):
        if args.serve:
            live_demo.serve(root, args.port, con.print)  # refuses a folder that isn't an untouched demo
        elif (root / "data").exists():
            con.print(f"Demo already exists at {root}. Use --reset to rebuild it.")
        else:
            raise ValueError(f"{root} has other files in it. Choose a new folder with --dir.")
        return 0
    rc = _build_demo(cfg, root, args.llm, con)
    if args.serve and rc == 0:
        live_demo.serve(root, args.port, con.print)
    return rc


def _build_demo(cfg: Config, root: Path, llm: bool, con: Console) -> int:
    from . import live_demo
    from .demo import OWNER, write_demo_statements
    from .printing import make_pdf

    root.mkdir(parents=True, exist_ok=True)
    text = DEFAULT_CONFIG_TOML.replace("self_names = []", f'self_names = ["{OWNER}"]')
    text = text.replace('model = "qwen2.5:3b"', f'model = "{cfg.llm.model}"')
    (root / CONFIG_NAME).write_text(text, encoding="utf-8")
    dcfg = load_config(root)
    cmd_init(dcfg, argparse.Namespace(quiet=True), con)
    paths = write_demo_statements(dcfg.inbox_dir)
    con.print(f"Wrote {len(paths)} synthetic statements (CSV, Excel, HTML-as-XLS, ruled and plain PDF) to {dcfg.inbox_dir}")
    rc = cmd_import(dcfg, argparse.Namespace(files=[], password=None, account=None, force=False, dry_run=False,
                                             no_llm=not llm), con)
    ledger, edf, cats, _ = _load(dcfg)
    imports = load_imports(dcfg)
    dcfg.report.latest_copy = False
    for spec in ("FY2025-26", "2026-10"):
        period = an.parse_period(spec, _today(), dcfg.report.fy_start_month)
        try:
            out = make_pdf(dcfg, edf, cats, period, imports, _today())
        except PrintError:  # no browser: the plainer layout doesn't need one
            out = make_pdf(dcfg, edf, cats, period, imports, _today(), basic=True)
        con.print(f"Sample report: [bold]{out}[/]")
    live_demo.seal(root)
    con.print(f"Try:  fin --project \"{root}\" summary   |   fin --project \"{root}\" ask \"where did my money go in 2026?\"")
    return rc


# --------------------------------------------------------------------------- parser

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="fin", description="Local-first money tracker for your bank statements.")
    p.add_argument("--project", help="project folder (default: the folder with config.toml)")
    p.add_argument("--version", action="version", version=f"fintrack {__version__}")
    sub = p.add_subparsers(dest="command", metavar="<command>")

    def add(name, func, text):
        sp = sub.add_parser(name, help=text, description=text)
        sp.set_defaults(func=func)
        return sp

    add("init", cmd_init, "create folders, config.toml and starter rule/category files")
    sp = add("ui", cmd_ui, "open the fintrack app in your browser (runs on this PC)")
    sp.add_argument("--port", type=int, default=8765)
    sp.add_argument("--phone", action="store_true", help="also serve to your phone over home Wi-Fi (secret link)")
    sp.add_argument("--no-browser", action="store_true", help="don't open a browser window")
    sp = add("import", cmd_import, "import statements from the inbox (or the given files/folders)")
    sp.add_argument("files", nargs="*", help="statement files or folders (default: everything in the inbox)")
    sp.add_argument("--password", help="password for protected PDFs (or set FIN_PDF_PASSWORD)")
    sp.add_argument("--account", help="file the statements under this account key, e.g. KOTAK-1234, or KOTAK-CARD-1234 for a credit card")
    sp.add_argument("--force", action="store_true", help="import even if already imported or balances do not reconcile")
    sp.add_argument("--dry-run", action="store_true", help="parse and check only; save nothing")
    sp.add_argument("--no-llm", action="store_true", help="skip the local AI step")
    sp = add("categorize", cmd_categorize, "re-apply rules and labels to every transaction (after editing CSVs)")
    sp.add_argument("--no-llm", action="store_true", help="skip the local AI step")
    sp.add_argument("--retry-llm", action="store_true", help="ask the AI again about merchants it labelled before")
    sp = add("review", cmd_review, "label the payees that matter most, interactively")
    sp.add_argument("--limit", type=int, default=20)
    sp = add("label", cmd_label, "label a payee for all past and future transactions")
    sp.add_argument("name", help="payee name as shown by 'fin txns' (partial is fine)")
    sp.add_argument("category", help="category name (partial is fine, e.g. 'rent')")
    sp.add_argument("--all", action="store_true", help="label every payee matching the name")
    sp = add("set", cmd_set, "change the category of one transaction")
    sp.add_argument("txn_id")
    sp.add_argument("category")
    sp.add_argument("--note", default="")
    sp = add("txns", cmd_txns, "list transactions")
    sp.add_argument("--period")
    sp.add_argument("--category")
    sp.add_argument("--search")
    sp.add_argument("--uncategorized", action="store_true")
    sp.add_argument("--limit", type=int, default=40)
    sp = add("summary", cmd_summary, "quick summary in the terminal")
    sp.add_argument("--period", help="2026-10, 2026-Q3, 2026, FY2025-26, last-month, ytd, ... (default: latest month)")
    sp = add("report", cmd_report, "build the PDF report (phone-friendly)")
    sp.add_argument("--period", action="append", help="repeat for several reports (default: latest month)")
    sp.add_argument("--layout", choices=["phone", "a4"])
    sp.add_argument("--open", action="store_true", help="open the PDF when done")
    sp.add_argument("--basic", action="store_true", help="plainer PDF that needs no browser")
    sp = add("schedule", cmd_schedule, "have last month's report made by itself")
    sp.add_argument("action", nargs="?", choices=["on", "off", "status", "run"], default="status",
                    help="turn it on or off, see what it does (default), or do now what it does once a day")
    sp.add_argument("--at", type=_time_of_day, default="09:00", metavar="HH:MM", help="time of day (default: 09:00)")
    sp.add_argument("--log", type=Path, help=argparse.SUPPRESS)  # for the job, which has no window
    sp = add("ask", cmd_ask, "ask a question in plain English (uses the local AI)")
    sp.add_argument("question", nargs="*")
    sp.add_argument("--no-summary", action="store_true", help="free-form answers: show the table only")
    sp.add_argument("--show-sql", action="store_true", help="print the SQL that produced the answer")
    sp = add("sql", cmd_sql, "run a read-only SQL query on table txns")
    sp.add_argument("query")
    add("check", cmd_check, "integrity check: duplicates, missing statements, balance continuity")
    add("status", cmd_status, "overview (default command)")
    add("categories", cmd_categories, "list categories and totals")
    add("doctor", cmd_doctor, "check the installation, fonts and local AI")
    sp = add("demo", cmd_demo, "build a demo project from synthetic statements")
    sp.add_argument("--dir", help="where to create it (default: ./demo)")
    sp.add_argument("--llm", action="store_true", help="also run the local AI on the demo data")
    sp.add_argument("--reset", action="store_true", help="rebuild an existing demo")
    sp.add_argument("--serve", action="store_true", help="run it as a public, read-only website (see docs/live-demo.md)")
    sp.add_argument("--port", type=int, help="port for --serve (default: the PORT environment variable, or 8000)")
    return p


def _time_of_day(text: str) -> str:
    try:
        return f"{datetime.strptime(text, '%H:%M'):%H:%M}"
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not a time such as 09:00 or 21:30") from None


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except (ValueError, OSError):
            pass
    args = build_parser().parse_args(argv)
    if not getattr(args, "log", None):
        return _run(args, _Console())
    with logged(args.log) as log:
        try:
            return _run(args, _Console(file=log, width=90, soft_wrap=True))
        except Exception:  # noqa: BLE001 - nobody would see it otherwise
            traceback.print_exc(file=log)
            return 1


def _run(args, con: Console) -> int:
    try:
        cfg = load_config(find_root(args.project))
        handler = getattr(args, "func", cmd_status)
        return handler(cfg, args, con) or 0
    except (StatementError, FileLockedError, ValueError, LLMError, PrintError) as exc:
        con.print(f"[red]Error:[/] {exc}")
        return 1
    except SchedulerError as exc:
        con.print(f"[red]Error:[/] {exc}", soft_wrap=True)  # it may have a line to copy
        return 1
    except KeyboardInterrupt:
        con.print("Interrupted.")
        return 130
