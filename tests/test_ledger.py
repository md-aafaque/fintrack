import shutil
from datetime import date
from pathlib import Path

import pytest

from fintrack.cli import main
from fintrack.config import load_config
from fintrack.demo import generate
from fintrack.importer import inbox_files, run_import
from fintrack.ledger import load_imports, load_ledger, save_ledger
from fintrack.reconcile import balance_gaps, missing_statements


def as_multiset(df):
    return sorted((r.date, round(r.credit - r.debit, 2), round(r.balance, 2)) for r in df.itertuples())


def test_full_import_matches_ground_truth(imported_project):
    led = load_ledger(imported_project)
    truth = generate()
    assert len(led) == len(truth)
    assert led["txn_id"].is_unique
    assert as_multiset(led) == sorted((t.date.isoformat(), t.amount / 100, t.balance / 100) for t in truth)
    assert balance_gaps(led) == []
    assert missing_statements(led, load_imports(imported_project)) == []


def test_reimport_is_a_no_op(project_copy, demo_files):
    before = load_ledger(project_copy)
    results, _ = run_import(project_copy, list(demo_files.values()))
    assert {r.status for r in results} == {"skipped"}
    assert load_ledger(project_copy).equals(before)


def test_a_file_with_nothing_new_counts_as_imported(project_copy, demo_files, tmp_path):
    same = tmp_path / "downloaded again.csv"
    same.write_bytes(demo_files["2026 Oct.csv"].read_bytes() + b"\n")
    assert [(r.status, r.added) for r in run_import(project_copy, [same])[0]] == [("imported", 0)]
    assert run_import(project_copy, [same])[0][0].status == "skipped"


def test_import_order_does_not_matter(project, demo_files, imported_project):
    files = list(demo_files.values())[::-1]
    for f in files:  # one at a time, newest first, overlapping files included
        run_import(project, [f])
    a, b = load_ledger(project), load_ledger(imported_project)
    assert sorted(a["txn_id"]) == sorted(b["txn_id"])
    assert balance_gaps(a) == []


def test_missing_statement_is_detected(project, demo_files):
    files = [p for n, p in demo_files.items() if n != "2025 Oct-Dec.pdf"]
    run_import(project, files)
    led = load_ledger(project)
    gaps = [g for g in balance_gaps(led) if not g.same_day]
    assert len(gaps) == 1
    assert gaps[0].after_date <= "2025-09-30" and gaps[0].at_date >= "2026-01-01"
    assert missing_statements(led, load_imports(project)) == [("KOTAK-4321", date(2025, 10, 1), date(2025, 12, 31))]


@pytest.mark.parametrize("files, days", [
    (["2025 Jul-Sep"], [(date(2025, 7, 1), date(2025, 9, 30))]),
    (["2026 Oct"], [(date(2026, 10, 1), date(2026, 10, 31))]),  # the newest one: no later balance shows it
    (["2026 mid-Mar-Jun"], [(date(2026, 4, 1), date(2026, 6, 30))]),  # another file has the end of March
    (["2025 Jul-Sep", "2025 Oct-Dec"], [(date(2025, 7, 1), date(2025, 12, 31))]),
    (["2025-Q1", "2026 Oct"], [(date(2025, 4, 1), date(2025, 6, 30)), (date(2026, 10, 1), date(2026, 10, 31))]),
    ([""], [(date(2025, 4, 1), date(2026, 10, 31))]),
])
def test_a_statement_whose_transactions_are_gone(imported_project, files, days):
    """It counted as imported, so nothing seemed to be missing (versions up to 0.3.0 could lose the transactions)."""
    led, imports = load_ledger(imported_project), load_imports(imported_project)
    led = led[~led["source_file"].str.contains("|".join(files))]
    assert missing_statements(led, imports) == [("KOTAK-4321", first, last) for first, last in days]


def test_transactions_that_are_gone_can_be_imported_again(project_copy, demo_files, capsys):
    cfg = project_copy
    before = load_ledger(cfg)
    save_ledger(cfg, before[~before["source_file"].str.contains("2025 Jul-Sep")])
    check = ["--project", str(cfg.root), "check"]
    assert main(check) == 1
    assert "Missing statement for Kotak ••4321: 1 Jul 2025 to 30 Sep 2025" in capsys.readouterr().out
    originals = sorted(cfg.archive_dir.rglob("*.*"))
    file = next(f for f in originals if "2025 Jul-Sep" in f.name)
    assert [(r.status, r.added) for r in run_import(cfg, [file])[0]] == [("imported", 175)]
    assert as_multiset(load_ledger(cfg)) == as_multiset(before)
    assert main(check) == 0
    assert run_import(cfg, [demo_files["2025 Jul-Sep.xlsx"]])[0][0].status == "skipped"
    assert sorted(cfg.archive_dir.rglob("*.*")) == originals


@pytest.mark.parametrize("by_name", [False, True])
def test_an_inbox_inside_the_statements_folder(project, demo_files, by_name):
    """An original must never be taken for the copy of itself and deleted."""
    config = project.root / "config.toml"
    config.write_text(config.read_text(encoding="utf-8").replace('inbox_dir   = "inbox"', 'inbox_dir = "statements/inbox"'), encoding="utf-8")
    cfg = load_config(project.root)
    cfg.inbox_dir.mkdir()
    file = Path(shutil.copy(demo_files["2025 Jul-Sep.xlsx"], cfg.inbox_dir))
    for _ in range(2):
        run_import(cfg, [file] if by_name else inbox_files(cfg), from_inbox=not by_name)
    run_import(cfg, inbox_files(cfg), from_inbox=True)
    assert [f.parent.name for f in cfg.archive_dir.rglob("*.xlsx")] == ["2025"]
    assert len(load_ledger(cfg)) == 175


def _csv(path, rows, opening):
    lines = ["Account No.,XXXXXX5555", f"Opening Balance,{opening:.2f}", "",
             "Date,Description,Debit,Credit,Balance"]
    bal = opening
    for d, narr, amt in rows:
        bal = round(bal + amt, 2)
        lines.append(f"{d},{narr},{-amt if amt < 0 else ''},{amt if amt > 0 else ''},{bal:.2f}")
    path.write_text("\n".join(lines), encoding="utf-8")
    return bal


def test_identical_same_day_payments_are_all_kept(project, tmp_path):
    rows = [("01-05-2025", "UPI/TEA STALL/1/UPI", -20.0), ("01-05-2025", "UPI/FRIEND/2/UPI", 20.0),
            ("01-05-2025", "UPI/TEA STALL/1/UPI", -20.0), ("01-05-2025", "UPI/TEA STALL/1/UPI", -20.0)]
    p = tmp_path / "s.csv"
    _csv(p, rows, 1000.0)
    run_import(project, [p])
    led = load_ledger(project)
    assert len(led) == 4  # rows 1 and 3 have identical date/amount/balance and are still both kept
    results, _ = run_import(project, [p], force=True)
    assert results[0].duplicates == 4 and results[0].added == 0


def test_year_end_posting_on_next_day_is_not_flagged(project, tmp_path):
    # Real Kotak case: the Apr-Mar statement ends with one row dated 1 Apr; the next statement
    # starts on 1 Apr with the other rows of that day. Balances chain, so no warning.
    first, second = tmp_path / "fy.csv", tmp_path / "next.csv"
    bal = _csv(first, [("31-03-2026", "UPI/A/1/UPI", -100.0), ("01-04-2026", "Int.Pd:1234:Q4", 50.0)], 1000.0)
    _csv(second, [("01-04-2026", "UPI/B/2/UPI", -30.0), ("02-04-2026", "UPI/C/3/UPI", -20.0)], bal)
    run_import(project, [first])
    results, _ = run_import(project, [second])
    assert (results[0].added, results[0].duplicates) == (2, 0)
    assert results[0].warnings == []
    assert balance_gaps(load_ledger(project)) == []


def test_partial_day_then_full_day(project, tmp_path):
    day = [("02-05-2025", "UPI/A/1/UPI", -100.0), ("02-05-2025", "UPI/B/2/UPI", -50.0),
           ("02-05-2025", "UPI/C/3/UPI", -25.0), ("03-05-2025", "UPI/D/4/UPI", 500.0)]
    first, second = tmp_path / "first.csv", tmp_path / "second.csv"
    _csv(first, day[:2], 1000.0)  # downloaded mid-day: only 2 of the day's 3 rows
    _csv(second, day, 1000.0)
    run_import(project, [first])
    results, _ = run_import(project, [second])
    assert (results[0].added, results[0].duplicates) == (2, 2)
    led = load_ledger(project).sort_values(["date", "day_seq"])
    assert list(led["narration"]) == [n for _, n, _ in day]
    assert balance_gaps(led) == []


def test_a_row_without_a_balance_is_not_a_gap(project, tmp_path):
    path = tmp_path / "a.csv"
    path.write_text("Account No.,XXXXXX5555\nDate,Description,Debit,Credit,Balance\n01-05-2025,UPI/A/1/UPI,100.00,,900.00\n"
                    "02-05-2025,UPI/B/2/UPI,50.00,,\n03-05-2025,UPI/C/3/UPI,,25.00,875.00", encoding="utf-8")
    assert run_import(project, [path])[0][0].status == "imported"
    led = load_ledger(project)
    assert balance_gaps(led) == []
    assert len(balance_gaps(led[led["debit"] != 50])) == 1  # without that row, there is one
