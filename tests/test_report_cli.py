import io
import re
from datetime import date

import pdfplumber
import pytest
from rich.table import Table

from fintrack import analytics as an
from fintrack import charts, cli
from fintrack.categorize import load_categories, load_merchants, load_overrides
from fintrack.cli import main
from fintrack.dashboard import overview
from fintrack.ledger import load_imports, load_ledger
from fintrack.printing import find_browser
from fintrack.report import generate

TODAY = date(2026, 11, 16)


def _text(path):
    with pdfplumber.open(path) as pdf:
        return len(pdf.pages), "\n".join(p.extract_text() or "" for p in pdf.pages)


@pytest.mark.parametrize("spec, layout, must_have", [
    ("2026-10", "phone", ["October 2026", "Where your money went", "Compared with Sep 2026", "Recurring payments",
                          "Largest one-off payments", "Verified"]),
    ("FY2025-26", "phone", ["FY 2025-26", "Tax-relevant totals", "Costliest month", "Balance at each month end"]),
    ("2026-Q3", "a4", ["Jul–Sep 2026", "Last 12 months"]),
])
def test_reports_render(project_copy, spec, layout, must_have):
    cfg = project_copy
    cats, _ = load_categories(cfg)
    edf = an.enrich(load_ledger(cfg), cats)
    out = generate(cfg, edf, cats, an.parse_period(spec, TODAY), load_imports(cfg), TODAY, layout=layout)
    pages, text = _text(out)
    assert pages >= 4
    for phrase in must_have:
        assert phrase in text, phrase
    assert (cfg.reports_dir / "Latest report.pdf").exists()


def test_report_for_period_without_data(project_copy):
    cfg = project_copy
    cats, _ = load_categories(cfg)
    edf = an.enrich(load_ledger(cfg), cats)
    with pytest.raises(ValueError, match="No data"):
        generate(cfg, edf, cats, an.parse_period("2019-01", TODAY), load_imports(cfg), TODAY)


def test_a_statement_without_balances_is_not_called_verified(project, tmp_path, capsys):
    file = tmp_path / "a.csv"
    file.write_text("Account No.,XXXXXX5555\nDate,Description,Debit,Credit\n01-10-2026,UPI/A/1/UPI,100.00,\n02-10-2026,UPI/B/2/UPI,,50.00\n")
    assert main(["--project", str(project.root), "import", str(file), "--no-llm"]) == 0
    assert main(["--project", str(project.root), "check"]) == 0
    out = " ".join(capsys.readouterr().out.split())
    assert "Not checked: a statement of Kotak ••5555 has nothing to check its amounts against." in out and "reconcile" not in out
    cats, _ = load_categories(project)
    args = an.enrich(load_ledger(project), cats), cats, an.parse_period("2026-10", TODAY), load_imports(project), TODAY
    health = overview(project, *args)["health"]
    assert (health["verified"], health["unchecked"]) == ("", ["Kotak ••5555"])
    _, text = _text(generate(project, *args))
    assert "Not checked: a statement of Kotak ••5555" in " ".join(text.split()) and "Verified" not in text


def test_charts_handle_empty_input():
    assert charts.ranked_bars([], 250) is None
    assert charts.dumbbell([], "a", "b", 250) is None
    png = charts.ranked_bars([("Rent & Home", 22000.0), ("Food", 9000.0)], 250)
    assert png[:8] == b"\x89PNG\r\n\x1a\n"


def test_cli_end_to_end(tmp_path, demo_files, capsys):
    root = str(tmp_path / "cli")
    assert main(["--project", root, "init"]) == 0
    files = [str(p) for p in demo_files.values()]
    assert main(["--project", root, "import", *files, "--no-llm"]) == 0
    assert main(["--project", root, "import", *files, "--no-llm"]) == 0  # second run: all skipped
    assert "already imported" in capsys.readouterr().out
    for cmd in (["summary", "--period", "2026-10"], ["txns", "--limit", "5"], ["check"], ["categories"],
                ["status"], ["sql", "SELECT category, COUNT(*) AS n FROM txns GROUP BY category"],
                ["report", "--period", "2026-10", *([] if find_browser() else ["--basic"])]):
        assert main(["--project", root, *cmd]) == 0, cmd
    out = " ".join(capsys.readouterr().out.split())  # a long temp path makes rich wrap inside the file name
    assert "All good" in out and "Money report 2026-10.pdf" in out

    assert main(["--project", root, "label", "SHREE BALAJI", "shopping"]) == 0
    from fintrack.config import load_config

    cfg = load_config(tmp_path / "cli")
    m = load_merchants(cfg)
    assert m.loc[m["key"] == "SHREEBALAJIENTERPRISES", "category"].iat[0] == "Shopping"
    led = load_ledger(cfg)
    assert (led.loc[led["counterparty_key"] == "SHREEBALAJIENTERPRISES", "category"] == "Shopping").all()

    tid = led.loc[led["counterparty_key"] == "INDIGO", "txn_id"].iat[0]
    assert main(["--project", root, "set", tid[:10], "Entertainment", "--note", "concert trip"]) == 0
    assert load_overrides(cfg)["txn_id"].tolist() == [tid]
    assert load_ledger(cfg).set_index("txn_id").loc[tid, "category"] == "Entertainment"
    assert main(["--project", root, "label", "NOBODY HERE", "shopping"]) == 1


@pytest.mark.parametrize("text, printed", [
    ("[bold]statement [oct].pdf[/]", "statement [oct].pdf"),
    ("in config.toml ([llm] enabled = false)", "in config.toml ([llm] enabled = false)"),
    ("[red]C:\\[data]\\[/] and [1], [/usr] and :tea:", "C:\\[data]\\ and [1], [/usr] and :tea:"),
])
def test_text_from_outside_is_printed_as_it_is(text, printed):
    for color in (None, "standard"):
        con = cli._Console(file=io.StringIO(), width=80, force_terminal=bool(color), color_system=color)
        con.print(text)
        table = Table(box=None, show_header=False)
        table.add_row(text)
        con.print(table)
        con.print("[bold]" + printed, markup=False)
        lines = [line.rstrip() for line in con.file.getvalue().splitlines()]
        assert [re.sub(r"\x1b\[[\d;]*m", "", line).strip() for line in lines] == [printed, printed, "[bold]" + printed]
        assert ("\x1b[" in lines[0]) == bool(color and text != printed)
