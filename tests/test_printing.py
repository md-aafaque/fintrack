"""Finding a browser to print with on Windows, Linux and macOS, and what happens without one."""

import os
import sys
from pathlib import Path

import pytest

from fintrack import printing
from fintrack.cli import main
from fintrack.printing import PrintError, find_browser, print_pdf

CHROMIUM = "chromium.exe" if os.name == "nt" else "chromium"


def program(folder: Path, name: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_text("#!/bin/sh\n", encoding="utf-8")
    path.chmod(0o755)
    return path


@pytest.fixture
def no_browser(monkeypatch, tmp_path):
    """A computer without Edge, Chrome or Chromium; returns its (empty) folder of commands."""
    folder = tmp_path / "commands"
    folder.mkdir()
    monkeypatch.delenv("FINTRACK_BROWSER", raising=False)
    monkeypatch.setenv("PATH", str(folder))
    monkeypatch.setattr(printing, "_install_paths", lambda: [])
    assert find_browser() is None
    return folder


def test_chromium_is_found_on_path(no_browser):
    program(no_browser, CHROMIUM)
    assert Path(find_browser()).name.lower() == CHROMIUM


def test_environment_variable_can_be_a_path_or_a_command(no_browser, monkeypatch, tmp_path):
    mine = program(tmp_path / "elsewhere", "my-browser")
    monkeypatch.setenv("FINTRACK_BROWSER", str(mine))
    assert find_browser() == str(mine)
    program(no_browser, CHROMIUM)
    monkeypatch.setenv("FINTRACK_BROWSER", "chromium")
    assert Path(find_browser()).name.lower() == CHROMIUM


def test_mac_apps_are_looked_for_in_both_application_folders(monkeypatch, tmp_path):
    monkeypatch.setattr(printing.sys, "platform", "darwin")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    paths = printing._install_paths()
    assert Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome") in paths
    assert tmp_path / "Applications/Chromium.app/Contents/MacOS/Chromium" in paths


def test_snap_chromium_prints_from_a_folder_it_can_read(monkeypatch, tmp_path):
    monkeypatch.setattr(printing.sys, "platform", "linux")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    assert printing._work_folder("/snap/bin/chromium") == tmp_path / "snap" / "chromium" / "common"
    assert printing._work_folder("/usr/bin/google-chrome") is None


@pytest.mark.parametrize("platform, advice", [("linux", "apt install chromium"), ("darwin", "brew install"), ("win32", "Edge or Chrome")])
def test_advice_fits_the_system(monkeypatch, platform, advice):
    monkeypatch.setattr(printing.sys, "platform", platform)
    assert advice in printing.no_browser_message() and "FINTRACK_BROWSER" in printing.no_browser_message()


def test_without_a_browser_report_explains_and_basic_still_works(no_browser, project_copy, capsys):
    report = ["--project", str(project_copy.root), "report", "--period", "2026-10"]
    pdf = project_copy.reports_dir / "Money report 2026-10.pdf"
    assert main(report) == 1
    assert "No Chrome, Chromium or Edge was found" in " ".join(capsys.readouterr().out.split())
    assert not pdf.exists()
    assert main([*report, "--basic"]) == 0
    assert pdf.read_bytes()[:5] == b"%PDF-"


def test_a_browser_that_fails_is_quoted(tmp_path):
    # Python is a handy stand-in: it starts, rejects Chromium's options on stderr and writes no PDF
    with pytest.raises(PrintError, match="did not produce a PDF. It said: ."):
        print_pdf("<p>hi</p>", tmp_path / "out.pdf", sys.executable)
    assert not (tmp_path / "out.pdf").exists()
