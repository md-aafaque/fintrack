"""PDF reports printed by the browser engine (Edge / Chrome / Chromium, headless).

Why not reportlab: its embedded-font encoding is rendered as gibberish by some PDF viewers
(WPS Office among them). Chromium writes standard Identity-H fonts that every viewer handles,
and the PDF uses exactly the same design as the app. The older reportlab layout is still there
for computers without a browser, but only when asked for (fin report --basic): silently getting
a different-looking PDF is worse than being told what to install.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import date
from pathlib import Path

import pandas as pd

from . import analytics as an
from . import dashboard
from .categorize import Category
from .config import Config

WEB = Path(__file__).parent / "web"
PAGES = {"phone": ("100mm 178mm", "6mm 6mm 8mm", "88mm"), "a4": ("A4", "14mm", "182mm")}


# commands to look for on PATH; on Linux this is how every browser is found
_COMMANDS = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "microsoft-edge",
             "microsoft-edge-stable", "msedge", "chrome")


class PrintError(RuntimeError):
    """The PDF could not be made; the message says what to do about it."""


def _install_paths() -> list[Path]:
    """Where browsers live when they are not on PATH."""
    if sys.platform == "win32":
        pf86 = Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))
        pf = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
        local = Path(os.environ.get("LOCALAPPDATA", ""))
        return [pf86 / "Microsoft/Edge/Application/msedge.exe", pf / "Microsoft/Edge/Application/msedge.exe",
                pf / "Google/Chrome/Application/chrome.exe", local / "Google/Chrome/Application/chrome.exe"]
    if sys.platform == "darwin":
        return [folder / f"{app}.app/Contents/MacOS/{app}" for folder in (Path("/Applications"), Path.home() / "Applications")
                for app in ("Google Chrome", "Chromium", "Microsoft Edge")]
    return []


def find_browser() -> str | None:
    """FINTRACK_BROWSER (a path or a command) if it exists, else an installed Edge, Chrome or Chromium."""
    env = os.environ.get("FINTRACK_BROWSER")
    if env:
        if Path(env).is_file():
            return env
        if shutil.which(env):
            return shutil.which(env)
    for p in _install_paths():
        if p.is_file():
            return str(p)
    return next((found for name in _COMMANDS if (found := shutil.which(name))), None)


def no_browser_message() -> str:
    install = {"win32": "Install Edge or Chrome",
               "darwin": "Install Chrome (brew install --cask google-chrome)",
               }.get(sys.platform, "Install Chrome or Chromium (Debian/Ubuntu: sudo apt install chromium, "
                                   "Fedora: sudo dnf install chromium)")
    return (f"No Chrome, Chromium or Edge was found, and PDFs are printed with one of them. {install}, or set "
            "FINTRACK_BROWSER to the browser's path. Without a browser, 'fin report --basic' makes a plainer PDF.")


def report_html(payload: dict, layout: str = "phone") -> str:
    size, margin, width = PAGES.get(layout, PAGES["phone"])
    css = (WEB / "app.css").read_text(encoding="utf-8") + (WEB / "print.css").read_text(encoding="utf-8")
    js = (WEB / "charts.js").read_text(encoding="utf-8") + "\n" + (WEB / "overview.js").read_text(encoding="utf-8")
    data = json.dumps(payload, default=str).replace("</", "<\\/")
    p = payload["period"]

    def nice(iso: str) -> str:
        d = date.fromisoformat(iso)
        return f"{d.day} {d:%b %Y}"

    def acct(a: str) -> str:
        bank, _, last = a.partition("-")
        return f"{bank.title()} &bull;&bull;{last}" if last.isdigit() else a

    accts = ", ".join(acct(a) for a in payload["accounts"])
    p = dict(p, start=nice(p["start"]), end=nice(p["end"]))
    payload = dict(payload, generated=nice(payload["generated"]))
    boot = """
      const d = JSON.parse(document.getElementById('report-data').textContent);
      const root = document.getElementById('body');
      renderOverview(root, d, { interactive: false });
      document.documentElement.dataset.ready = '1';
    """
    return f"""<!doctype html>
<html lang="en-IN" class="print {layout}" data-theme="light"><head><meta charset="utf-8">
<title>Money report - {p['label']}</title>
<style>@page {{ size: {size}; margin: {margin}; }} body {{ width: {width}; }} {css}</style></head>
<body><main class="main">
<header class="report-head"><div class="kicker-sm">MONEY REPORT</div><h1>{p['label']}</h1>
<div class="ov-span">{accts} &middot; {p['start']} to {p['end']} &middot; {payload['count']} transactions &middot; generated on this PC, {payload['generated']}</div></header>
<div id="body"></div></main>
<script id="report-data" type="application/json">{data}</script>
<script>{js}</script><script>{boot}</script></body></html>"""


def _work_folder(browser: str) -> Path | None:
    """Where to put the page being printed; None = the system's temp folder.

    Chromium from the Snap store (what 'apt install chromium' gives you on Ubuntu) has a private /tmp
    and can't read ours, but both sides can use the snap's own folder in your home directory."""
    if sys.platform.startswith("linux") and (browser.startswith("/snap/") or
                                             (Path(browser).name == "chromium-browser" and Path("/snap/bin/chromium").exists())):
        folder = Path.home() / "snap" / "chromium" / "common"
        folder.mkdir(parents=True, exist_ok=True)
        return folder
    return None


def print_pdf(html: str, out_pdf: Path, browser: str) -> None:
    # ignore_cleanup_errors: a browser helper process may hold its profile open for a moment longer
    with tempfile.TemporaryDirectory(prefix="fintrack-print-", dir=_work_folder(browser),
                                     ignore_cleanup_errors=True) as tmp:
        src = Path(tmp) / "report.html"
        src.write_text(html, encoding="utf-8")
        target = Path(tmp) / "report.pdf"
        cmd = [browser, "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
               "--disable-extensions", "--disable-sync", f"--user-data-dir={Path(tmp) / 'profile'}",
               "--no-pdf-header-footer", "--print-to-pdf-no-header", "--virtual-time-budget=10000",
               f"--print-to-pdf={target}", src.as_uri()]
        if hasattr(os, "geteuid") and os.geteuid() == 0:  # e.g. in a container: Chromium won't sandbox root
            cmd[1:1] = ["--no-sandbox", "--disable-dev-shm-usage"]
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        log = Path(tmp) / "browser.log"  # a file, not a pipe: helper processes would keep a pipe open
        try:
            with open(log, "wb") as fh:
                subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=fh, stderr=fh, timeout=120, creationflags=flags)
        except subprocess.TimeoutExpired as exc:
            raise PrintError(f"{Path(browser).name} took more than 2 minutes to print the PDF, so it was stopped.") from exc
        except OSError as exc:
            raise PrintError(f"Could not start {browser} to print the PDF ({exc}).") from exc
        if not target.is_file() or target.stat().st_size < 1000:
            said = [line.strip() for line in log.read_text(encoding="utf-8", errors="replace").splitlines() if line.strip()]
            raise PrintError(f"{Path(browser).name} did not produce a PDF." + (f" It said: {said[-1][:300]}" if said else ""))
        out_pdf.parent.mkdir(parents=True, exist_ok=True)
        tmp_out = out_pdf.with_suffix(".tmp.pdf")
        shutil.copyfile(target, tmp_out)
        tmp_out.replace(out_pdf)


def slug(p: an.Period) -> str:
    if p.kind == "month":
        return f"{p.start:%Y-%m}"
    if p.kind == "quarter":
        return f"{p.start.year}-Q{(p.start.month - 1) // 3 + 1}"
    if p.kind == "year":
        return str(p.start.year)
    if p.kind == "fy":
        return p.label.replace(" ", "")
    return f"{p.start:%Y-%m-%d} to {p.end:%Y-%m-%d}"


def make_pdf(cfg: Config, edf: pd.DataFrame, cats: dict[str, Category], period: an.Period,
             imports: pd.DataFrame, today: date, layout: str | None = None, basic: bool = False) -> Path:
    """Write the report PDF. basic=True uses the older reportlab layout, which needs no browser."""
    layout = layout or cfg.report.layout
    if basic:
        from .report import generate

        return generate(cfg, edf, cats, period, imports, today, layout=layout)
    browser = find_browser()
    if browser is None:
        raise PrintError(no_browser_message())
    payload = dashboard.overview(cfg, edf, cats, period, imports, today)
    out = cfg.reports_dir / f"Money report {slug(period)}{'' if layout == 'phone' else ' (A4)'}.pdf"
    print_pdf(report_html(payload, layout), out, browser)
    if cfg.report.latest_copy:
        try:
            shutil.copyfile(out, cfg.reports_dir / "Latest report.pdf")
        except PermissionError:
            pass
    return out
