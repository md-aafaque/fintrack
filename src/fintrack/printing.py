"""PDF reports printed by the browser engine (Edge / Chrome, headless).

Why not reportlab: its embedded-font encoding is rendered as gibberish by some PDF viewers
(WPS Office among them). Chromium writes standard Identity-H fonts that every viewer handles,
and the PDF uses exactly the same design as the app. reportlab stays as a fallback.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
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


def find_browser() -> str | None:
    env = os.environ.get("FINTRACK_BROWSER")
    if env and Path(env).is_file():
        return env
    pf86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    pf = os.environ.get("ProgramFiles", r"C:\Program Files")
    local = os.environ.get("LOCALAPPDATA", "")
    for p in (Path(pf86) / "Microsoft/Edge/Application/msedge.exe", Path(pf) / "Microsoft/Edge/Application/msedge.exe",
              Path(pf) / "Google/Chrome/Application/chrome.exe", Path(local) / "Google/Chrome/Application/chrome.exe"):
        if p.is_file():
            return str(p)
    for name in ("msedge", "chrome", "google-chrome", "chromium", "chromium-browser"):
        if shutil.which(name):
            return shutil.which(name)
    return None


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


def print_pdf(html: str, out_pdf: Path, browser: str) -> None:
    with tempfile.TemporaryDirectory(prefix="fintrack-print-") as tmp:
        src = Path(tmp) / "report.html"
        src.write_text(html, encoding="utf-8")
        target = Path(tmp) / "report.pdf"
        cmd = [browser, "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
               "--disable-extensions", "--disable-sync", f"--user-data-dir={Path(tmp) / 'profile'}",
               "--no-pdf-header-footer", "--print-to-pdf-no-header", "--virtual-time-budget=10000",
               f"--print-to-pdf={target}", src.as_uri()]
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120, creationflags=flags)
        if not target.is_file() or target.stat().st_size < 1000:
            raise RuntimeError("The browser did not produce a PDF.")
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
             imports: pd.DataFrame, today: date, layout: str | None = None) -> Path:
    layout = layout or cfg.report.layout
    browser = find_browser()
    if browser is None:  # fallback: the older reportlab renderer
        from .report import generate

        return generate(cfg, edf, cats, period, imports, today, layout=layout)
    payload = dashboard.overview(cfg, edf, cats, period, imports, today)
    out = cfg.reports_dir / f"Money report {slug(period)}{'' if layout == 'phone' else ' (A4)'}.pdf"
    print_pdf(report_html(payload, layout), out, browser)
    if cfg.report.latest_copy:
        try:
            shutil.copyfile(out, cfg.reports_dir / "Latest report.pdf")
        except PermissionError:
            pass
    return out
