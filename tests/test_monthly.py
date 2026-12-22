"""`fin schedule run`: when is last month's report made, and when is it made again?"""

import re
import sys
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

from conftest import lock_pdfs
from fintrack import monthly, scheduler
from fintrack.categorize import PAYEE_COLUMNS, recategorize, save_payees
from fintrack.cli import main
from fintrack.demo import statement_transactions, write_pdf_plain
from fintrack.ledger import IMPORT_COLUMNS, load_ledger
from fintrack.printing import PrintError, find_browser

# --------------------------------------------------------------------------- is a month complete?


def books(*files):
    """The ledger and the list of imports after these files: account, first and last day, and day of the import. Each has
    a transaction on its first and last day, and on the 1st of every month in between unless it is "quiet".
    "jump": the balance doesn't carry on from the file before. "lost": its transactions aren't in the ledger."""
    rows, log = [], []
    for i, (acct, first, last, imported, *how) in enumerate(files):
        name = f"file {i}"
        log.append({"sha256": name, "archived_as": name, "account": acct, "period_start": first, "period_end": last, "added": "2",
                    "opening_balance": "50.00" if "jump" in how else "100.00", "closing_balance": "100.00", "verified": "yes",
                    "imported_at": f"{imported} 09:00:00"})
        if "lost" in how:
            continue
        between = [] if "quiet" in how else [f"{d:%Y-%m-%d}" for d in pd.date_range(first, last, freq="MS")]
        rows += [{"txn_id": f"{i}{day}", "account": acct, "date": day, "source_file": name, "category": "Shopping",
                  "counterparty": "SHOP"} for day in sorted({first, *between, last})]
    return pd.DataFrame(rows), pd.DataFrame(log).reindex(columns=IMPORT_COLUMNS)


def described(months):
    out = []
    for m in months:
        text = f"{m.period.start:%b}"
        if m.ready:
            text += " ready"
        if m.waiting_for:
            text += (" without " if m.ready else " waits for ") + ",".join(m.waiting_for)
        if m.waiting_for and m.until and not m.ready:
            text += f" until {m.until}"
        out.append(text)
    return out


SEPT = ("BANK", "2026-09-01", "2026-09-30", "2026-10-01")
OCT = ("BANK", "2026-10-01", "2026-10-31", "2026-11-01")


@pytest.mark.parametrize("today, files, expected", [
    ("2026-11-02", [SEPT, OCT], ["Sep ready", "Oct ready"]),
    ("2026-10-31", [SEPT, OCT], ["Sep ready"]),  # October isn't over (and nothing is there for August)
    ("2026-11-02", [SEPT], ["Sep ready", "Oct waits for BANK"]),
    ("2026-11-25", [SEPT], ["Sep ready", "Oct waits for BANK"]),  # without any statement there is nothing to report
    ("2027-01-05", [("BANK", "2026-11-01", "2026-12-31", "2027-01-02")], ["Nov ready", "Dec ready"]),
    # one statement for several months; and one that goes on into this month
    ("2026-11-02", [("BANK", "2026-04-01", "2026-10-31", "2026-11-01")], ["Sep ready", "Oct ready"]),
    ("2026-11-18", [("BANK", "2026-10-01", "2026-11-17", "2026-11-18")], ["Oct ready"]),
    # half of October, imported in October
    ("2026-11-02", [SEPT, ("BANK", "2026-10-01", "2026-10-15", "2026-10-16")], ["Sep ready", "Oct waits for BANK"]),
    # the second account's statement comes later, or never
    ("2026-11-19", [OCT, ("SECOND", "2026-10-01", "2026-10-20", "2026-10-21")], ["Oct waits for SECOND until 2026-11-20"]),
    ("2026-11-20", [OCT, ("SECOND", "2026-10-01", "2026-10-20", "2026-10-21")], ["Oct ready without SECOND"]),
    ("2026-11-02", [OCT, ("SECOND", "2026-09-01", "2026-09-30", "2026-10-01")],
     ["Sep ready", "Oct waits for SECOND until 2026-11-20"]),
    ("2026-11-02", [SEPT, OCT, ("CLOSED", "2026-07-01", "2026-08-20", "2026-08-21")], ["Sep ready", "Oct ready"]),
    ("2026-11-22", [OCT, ("NEW", "2026-11-05", "2026-11-20", "2026-11-21")], ["Oct ready"]),
    ("2026-11-22", [SEPT, ("BANK", "2026-10-01", "2026-10-15", "2026-10-16"), ("NEW", "2026-11-05", "2026-11-20", "2026-11-21")],
     ["Sep ready", "Oct waits for BANK"]),
    # what you bought with the card after the 12th is on its next statement
    ("2026-11-02", [SEPT, OCT, ("BANK-CARD-1", "2026-09-13", "2026-10-12", "2026-10-14")],
     ["Sep ready", "Oct waits for BANK-CARD-1 until 2026-11-20"]),
    ("2026-11-14", [SEPT, OCT, ("BANK-CARD-1", "2026-09-13", "2026-10-12", "2026-10-14"),
                    ("BANK-CARD-1", "2026-10-13", "2026-11-12", "2026-11-14")], ["Sep ready", "Oct ready"]),
    ("2026-11-02", [("BANK-CARD-1", "2026-10-01", "2026-10-31", "2026-11-01")], ["Oct ready"]),
    # a card whose last statement but one is missing, and one that isn't used any more
    ("2026-11-02", [SEPT, OCT, ("BANK-CARD-1", "2026-08-13", "2026-09-12", "2026-09-14")],
     ["Sep ready without BANK-CARD-1", "Oct waits for BANK-CARD-1 until 2026-11-20"]),
    ("2026-11-02", [SEPT, OCT, ("BANK-CARD-1", "2026-07-13", "2026-08-12", "2026-08-14")],
     ["Sep ready without BANK-CARD-1", "Oct ready"]),
    # a file that doesn't print its period seems to end with its last transaction
    ("2026-11-02", [("BANK", "2026-10-01", "2026-10-28", "2026-11-01")], ["Oct ready"]),
    ("2026-11-02", [("BANK", "2026-10-01", "2026-10-28", "2026-10-28")], ["Oct waits for BANK"]),
    ("2026-11-02", [("BANK", "2026-10-01", "2026-10-24", "2026-11-01")], ["Oct waits for BANK"]),
    ("2026-11-02", [("BANK-CARD-1", "2026-10-01", "2026-10-28", "2026-11-01")], ["Oct waits for BANK-CARD-1"]),
    ("2026-11-02", [("BANK", "2026-09-01", "2026-09-28", "2026-10-01")], ["Sep ready", "Oct waits for BANK"]),
    ("2026-11-02", [("BANK", "2026-10-01", "2026-10-20", "2026-10-21"), ("BANK", "2026-10-21", "2026-10-28", "2026-11-01", "lost")],
     ["Oct waits for BANK"]),
    # days missing in the middle of the month, before it, or after it
    ("2026-11-02", [("BANK", "2026-10-01", "2026-10-10", "2026-11-01"), ("BANK", "2026-10-20", "2026-10-31", "2026-11-01", "jump")],
     ["Oct waits for BANK"]),
    ("2026-11-02", [("BANK", "2026-08-01", "2026-08-10", "2026-11-01"), ("BANK", "2026-10-01", "2026-10-31", "2026-11-01", "jump")],
     ["Sep waits for BANK", "Oct ready"]),
    ("2026-11-22", [OCT, ("BANK", "2026-11-10", "2026-11-20", "2026-11-21", "jump")], ["Oct ready"]),
    ("2026-11-02", [OCT, ("SECOND", "2026-10-01", "2026-10-10", "2026-11-01"),
                    ("SECOND", "2026-10-20", "2026-10-31", "2026-11-01", "jump")], ["Oct waits for SECOND until 2026-11-20"]),
    # nothing happened in October
    ("2026-11-02", [("BANK", "2026-09-05", "2026-11-01", "2026-11-02", "quiet")], ["Sep ready"]),
    ("2026-12-02", [("BANK", "2026-07-01", "2026-07-31", "2026-08-01")], []),
])
def test_when_a_report_is_due(project, today, files, expected):
    assert described(monthly.recent_months(project, *books(*files), date.fromisoformat(today))) == expected


# --------------------------------------------------------------------------- the whole run

def statement(folder: Path, month: str, *extra: str, account: str = "7777", opening: int = 5000) -> Path:
    """A month with two payments (and more, as "day,text,amount"); the balance carries on if the others are the same."""
    y, m = map(int, month.split("-"))
    end = pd.Period(month).days_in_month
    lines = [f"Account No.,XXXXXX{account}", f"Period,01-{m:02d}-{y} to {end}-{m:02d}-{y}", f"Opening Balance,{opening}.00", "",
             "Date,Description,Debit,Credit,Balance"]
    for row in ["03,UPI/SWIGGY/1/UPI,200", "17,UPI/CHAI POINT/2/UPI,100", *extra]:
        day, text, amount = row.split(",")
        opening -= int(amount)
        lines.append(f"{day}-{m:02d}-{y},{text},{amount}.00,,{opening}.00")
    file = folder / f"{month}-{account}{'x' * len(extra)}.csv"
    file.write_text("\n".join(lines), encoding="utf-8")
    return file


class Desk:
    """A project, a date and a printer that only notes what it was asked to print."""

    def __init__(self, cfg, monkeypatch, capsys):
        self.cfg, self.inbox, self.capsys, self.printed = cfg, cfg.inbox_dir, capsys, []
        self.monkeypatch = monkeypatch
        self.today("2026-11-02")
        monkeypatch.setattr(monthly, "make_pdf", self.print)

    def today(self, day):
        self.monkeypatch.setattr("fintrack.cli._today", lambda: date.fromisoformat(day))

    def print(self, cfg, edf, cats, period, imports, today):
        self.printed.append(period.short + (" (latest)" if cfg.report.latest_copy else ""))
        return cfg.reports_dir / f"{period.short}.pdf"

    def run(self, *command, rc=0):
        """What was printed as a PDF, and what as text."""
        self.printed = []
        assert main(["--project", str(self.cfg.root), *(command or ("schedule", "run"))]) == rc
        return self.printed, re.sub(r"\s+", " ", self.capsys.readouterr().out)


@pytest.fixture
def desk(project, monkeypatch, capsys):
    return Desk(project, monkeypatch, capsys)


def test_the_report_comes_with_the_statement(desk):
    assert desk.run() == ([], "No transactions yet. Put statements in the inbox folder and run fin import (or try fin demo to "
                              "see a sample). ")
    statement(desk.inbox, "2026-09")
    printed, text = desk.run()
    assert printed == ["Sep 2026 (latest)"]
    assert "2 rows: 2 new" in text and "Report: " in text and "Next: fin report" not in text
    assert text.endswith("October 2026: waiting for the statement of Kotak ••7777. ")
    assert desk.run() == ([], "Nothing new. October 2026: waiting for the statement of Kotak ••7777. ")
    statement(desk.inbox, "2026-10", opening=4700)
    assert desk.run()[0] == ["Oct 2026 (latest)"]
    assert desk.run() == ([], "Nothing new. ")
    desk.today("2026-12-01")
    assert desk.run() == ([], "Nothing new. November 2026: waiting for the statement of Kotak ••7777. ")


def test_both_months_at_once(desk):
    statement(desk.inbox, "2026-09")
    statement(desk.inbox, "2026-10", opening=4700)
    assert desk.run()[0] == ["Sep 2026 (latest)", "Oct 2026 (latest)"]  # so October is the latest in the end


def test_a_correction_makes_the_report_again(desk):
    statement(desk.inbox, "2026-09")
    statement(desk.inbox, "2026-10", opening=4700)
    desk.run()
    led = load_ledger(desk.cfg)
    in_september = led.loc[led["date"] == "2026-09-17", "txn_id"].iat[0]
    for category in ("Groceries", "Shopping", "Groceries"):  # also back to what an earlier report said
        desk.run("set", in_september, category)
        printed, text = desk.run()
        assert printed == ["Sep 2026"]  # October stays the latest
        assert text.startswith("Report: ") and "Nothing new" not in text
    desk.run("label", "SWIGGY", "Groceries")
    assert desk.run()[0] == ["Sep 2026 (latest)", "Oct 2026 (latest)"]
    assert desk.run()[0] == []
    save_payees(desk.cfg, pd.DataFrame([["SWIGGY", "", "Swiggy (food)"]], columns=PAYEE_COLUMNS))
    recategorize(desk.cfg)
    assert desk.run()[0] == ["Sep 2026 (latest)", "Oct 2026 (latest)"]


def test_without_a_latest_report(desk):
    config = desk.cfg.root / "config.toml"
    config.write_text(config.read_text(encoding="utf-8").replace("latest_copy = true", "latest_copy = false"), encoding="utf-8")
    statement(desk.inbox, "2026-10")
    assert desk.run()[0] == ["Oct 2026"]


def test_a_statement_that_comes_after_the_20th(desk):
    statement(desk.inbox, "2026-09", account="8888")
    for month, opening in (("2026-09", 5000), ("2026-10", 4700)):
        statement(desk.inbox, month, opening=opening)
    printed, text = desk.run()
    assert printed == ["Sep 2026 (latest)"]
    assert "October 2026: waiting for the statement of Kotak ••8888, until 20 Nov 2026 at most." in text
    desk.today("2026-11-20")
    printed, text = desk.run()
    assert printed == ["Oct 2026 (latest)"]
    without = r"October 2026: the report was made on \d+ \w+ \d{4}, without the statement of Kotak ••8888\. $"
    assert re.search(without, text) and re.match("Nothing new. " + without, desk.run()[1])
    statement(desk.inbox, "2026-10", account="8888", opening=4700)
    assert desk.run()[0] == ["Oct 2026 (latest)"]


def test_a_file_that_fails_does_not_stop_the_report(desk):
    statement(desk.inbox, "2026-10")
    (desk.inbox / "notes.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    printed, text = desk.run(rc=1)
    assert printed == ["Oct 2026 (latest)"] and "notes.csv: no transaction table found" in text
    assert desk.run(rc=1)[0] == []


def test_if_the_pdf_fails_it_is_tried_again(desk, monkeypatch):
    def no_browser(*_args):
        raise PrintError("No Chrome was found.")

    statement(desk.inbox, "2026-10")
    monkeypatch.setattr(monthly, "make_pdf", no_browser)
    assert "Error: No Chrome was found." in desk.run(rc=1)[1]
    monkeypatch.setattr(monthly, "make_pdf", desk.print)
    assert desk.run()[0] == ["Oct 2026 (latest)"]


@pytest.mark.skipif(find_browser() is None, reason="needs Chrome, Chromium or Edge")
def test_a_real_pdf(project, monkeypatch):
    monkeypatch.setattr("fintrack.cli._today", lambda: date(2026, 11, 2))
    statement(project.inbox_dir, "2026-10")
    assert main(["--project", str(project.root), "schedule", "run"]) == 0
    made, latest = project.reports_dir / "Money report 2026-10.pdf", project.reports_dir / "Latest report.pdf"
    assert made.read_bytes().startswith(b"%PDF") and latest.read_bytes() == made.read_bytes()


# --------------------------------------------------------------------------- as a job, without a window

def as_a_job(desk, rc=0):
    log = desk.cfg.data_dir / scheduler.LOG_NAME
    printed, text = desk.run("schedule", "run", "--log", str(log), rc=rc)
    assert text == ""
    return printed, scheduler.last_run(desk.cfg)[1]


def test_the_log(desk, monkeypatch):
    monkeypatch.setattr("sys.stdin", None)  # as with pythonw
    statement(desk.inbox, "2026-10")
    printed, text = as_a_job(desk)
    assert printed == ["Oct 2026 (latest)"]
    lines = text.splitlines()
    assert "    2 rows: 2 new, 0 already had · balance verified".strip() in [line.strip() for line in lines]
    assert lines[-1] == f"Report: {desk.cfg.reports_dir / 'Oct 2026.pdf'}"  # not wrapped, however long it is
    assert as_a_job(desk) == ([], "Nothing new.")
    assert (desk.cfg.data_dir / scheduler.LOG_NAME).read_text(encoding="utf-8").count("===\n") == 2


def test_the_log_does_not_grow_for_ever(desk):
    log = desk.cfg.data_dir / scheduler.LOG_NAME
    log.write_text("".join(f"=== 2026-01-01 09:{i:02d} ===\nrun {i}\n=== not a run ===\n" for i in range(60)) * 2, encoding="utf-8")
    as_a_job(desk)
    text = log.read_text(encoding="utf-8")
    assert len(re.findall(r"(?m)^=== \d.*===$", text)) == scheduler.KEEP_RUNS + 1
    assert text.startswith("=== 2026-01-01 09:00 ===\nrun 0\n=== not a run ===\n") and "No transactions yet" in text


def test_a_locked_pdf_without_anybody_to_ask(desk, monkeypatch):
    lock_pdfs(monkeypatch, "secret")
    write_pdf_plain(desk.inbox / "locked.pdf", statement_transactions(), date(2025, 7, 1), date(2025, 9, 30))
    monkeypatch.setattr("sys.stdin", None)
    assert "locked.pdf: this PDF is password-protected" in as_a_job(desk, rc=1)[1]
    assert (desk.inbox / "locked.pdf").exists()
    monkeypatch.setenv("FIN_PDF_PASSWORD_BANK", "secret")
    assert "locked.pdf" in as_a_job(desk)[1]
    assert not (desk.inbox / "locked.pdf").exists()


@pytest.mark.parametrize("what", ["a mistake in config.toml", "a bug"])
def test_errors_end_up_in_the_log(desk, monkeypatch, what):
    def broken(*_args):
        print("one word")
        print("and another", file=sys.stderr)
        return 1 / 0

    if what == "a bug":
        monkeypatch.setattr(monthly, "make_due", broken)
        statement(desk.inbox, "2026-10")
        expected = r"one word\nand another\nTraceback .*\nZeroDivisionError: division by zero$"
    else:
        (desk.cfg.root / "config.toml").write_text("[paths\n", encoding="utf-8")
        expected = "^Error: config.toml has a syntax error"
    assert re.search(expected, as_a_job(desk, rc=1)[1], re.DOTALL)
