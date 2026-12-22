from datetime import date

from fintrack.demo import generate
from fintrack.importer import run_import
from fintrack.ledger import load_imports, load_ledger
from fintrack.reconcile import balance_gaps, coverage, holes


def as_multiset(df):
    return sorted((r.date, round(r.credit - r.debit, 2), round(r.balance, 2)) for r in df.itertuples())


def test_full_import_matches_ground_truth(imported_project):
    led = load_ledger(imported_project)
    truth = generate()
    assert len(led) == len(truth)
    assert led["txn_id"].is_unique
    assert as_multiset(led) == sorted((t.date.isoformat(), t.amount / 100, t.balance / 100) for t in truth)
    assert balance_gaps(led) == []
    assert all(not holes(iv) for iv in coverage(led, load_imports(imported_project)).values())


def test_reimport_is_a_no_op(project_copy, demo_files):
    before = load_ledger(project_copy)
    results, _ = run_import(project_copy, list(demo_files.values()))
    assert {r.status for r in results} == {"skipped"}
    assert load_ledger(project_copy).equals(before)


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
    cov = coverage(led, load_imports(project))
    assert holes(cov["KOTAK-4321"]) == [(date(2025, 10, 1), date(2025, 12, 31))]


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
