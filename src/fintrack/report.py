"""Phone-friendly PDF report.

Pages are 100 mm wide (about a phone screen at fit-width) with 10 pt body text, so the
PDF reads comfortably on a phone without zooming. `layout = "a4"` gives a printable version.
"""

from __future__ import annotations

import io
import shutil
from datetime import date, timedelta
from pathlib import Path
from xml.sax.saxutils import escape

import pandas as pd
from PIL import Image as PILImage
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    BaseDocTemplate,
    CondPageBreak,
    Frame,
    Image,
    KeepTogether,
    PageTemplate,
    Paragraph,
    Spacer,
    Table,
    TableStyle,
)

from . import analytics as an
from . import charts
from .categorize import Category
from .config import Config
from .fonts import font_set
from .narration import display_name
from .reconcile import balance_gaps, coverage, missing_statements, unchecked
from .util import account_label, fmt_date, fmt_inr

LAYOUTS = {
    "phone": {"size": (100 * mm, 178 * mm), "margin": 6 * mm, "chart_max": 100 * mm},
    "a4": {"size": A4, "margin": 16 * mm, "chart_max": 140 * mm},
}

_REG, _SB = "FinUI", "FinUI-SB"
_C = colors.HexColor
INK, INK2, MUTED = _C("#0b0b0b"), _C("#52514e"), _C("#898781")
GRID, AXIS, TILE = _C("#e1e0d9"), _C("#c3c2b7"), _C("#f4f4f1")
GOOD_HEX, BAD_HEX = "#006300", "#d03b3b"


def _register_fonts() -> None:
    if _REG in pdfmetrics.getRegisteredFontNames():
        return
    fs = font_set()
    pdfmetrics.registerFont(TTFont(_REG, fs.regular))
    pdfmetrics.registerFont(TTFont(_SB, fs.semibold))


def _styles() -> dict[str, ParagraphStyle]:
    def s(name, size, leading, color=INK, font=_REG, **kw):
        return ParagraphStyle(name, fontName=font, fontSize=size, leading=leading, textColor=color, **kw)

    return {
        "kicker": s("kicker", 8, 10, MUTED, _SB),
        "h1": s("h1", 19, 23, INK, _SB),
        "sub": s("sub", 8.5, 12, INK2, spaceBefore=3),
        "h2": s("h2", 13, 16, INK, _SB, spaceBefore=16, spaceAfter=7),
        "body": s("body", 10, 14),
        "bullet": s("bullet", 10, 14, leftIndent=10, bulletIndent=0, spaceAfter=5),
        "note": s("note", 8.5, 11.5, INK2),
        "small": s("small", 7.5, 10, MUTED),
        "cell": s("cell", 9.5, 12),
        "cell_r": s("cell_r", 9.5, 12, alignment=2),
        "cell_sub": s("cell_sub", 7.5, 9.5, MUTED),
        "th": s("th", 8, 10, INK2, _SB),
        "th_r": s("th_r", 8, 10, INK2, _SB, alignment=2),
        "tile_label": s("tile_label", 8.5, 11, INK2),
        "tile_value": s("tile_value", 15.5, 19, INK, _SB),
        "tile_delta": s("tile_delta", 8, 10.5, INK2),
    }


class _Fmt:
    def __init__(self):
        fs = font_set()
        self.rupee, self.minus = fs.rupee, fs.minus

    def money(self, x, decimals: int = 0, signed: bool = False) -> str:
        return fmt_inr(x, decimals=decimals, symbol=self.rupee, minus=self.minus, signed=signed)

    def pct_change(self, ch: float | None) -> str:
        if ch is None:
            return "-"
        return f"{'+' if ch > 0 else self.minus if ch < 0 else ''}{abs(ch) * 100:.0f}%"


def _png_image(png: bytes, width: float) -> Image:
    w, h = PILImage.open(io.BytesIO(png)).size
    return Image(io.BytesIO(png), width=width, height=width * h / w)


def _table(rows: list[list], widths: list[float], numeric_cols: set[int], header: bool = True,
           extra: list | None = None) -> Table:
    t = Table(rows, colWidths=widths, repeatRows=1 if header else 0)
    style = [
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 5),
        ("RIGHTPADDING", (-1, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 3.5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5),
        ("LINEBELOW", (0, 1 if header else 0), (-1, -1), 0.4, GRID),
        ("FONT", (0, 0), (-1, -1), _REG, 9.5),
        ("TEXTCOLOR", (0, 0), (-1, -1), INK),
    ]
    if header:
        style += [("FONT", (0, 0), (-1, 0), _SB, 8), ("TEXTCOLOR", (0, 0), (-1, 0), INK2),
                  ("LINEBELOW", (0, 0), (-1, 0), 0.6, AXIS), ("BOTTOMPADDING", (0, 0), (-1, 0), 4)]
    for c in numeric_cols:
        style.append(("ALIGN", (c, 0), (c, -1), "RIGHT"))
    t.setStyle(TableStyle(style + (extra or [])))
    return t


def _title(name: str) -> str:
    return display_name(name)


def _slug(p: an.Period) -> str:
    if p.kind == "month":
        return f"{p.start:%Y-%m}"
    if p.kind == "quarter":
        return f"{p.start.year}-Q{(p.start.month - 1) // 3 + 1}"
    if p.kind == "year":
        return str(p.start.year)
    if p.kind == "fy":
        return p.label.replace(" ", "")
    return f"{p.start:%Y-%m-%d} to {p.end:%Y-%m-%d}"


# --------------------------------------------------------------------------- builder

def generate(cfg: Config, edf: pd.DataFrame, cats: dict[str, Category], period: an.Period,
             imports: pd.DataFrame, today: date, layout: str | None = None,
             out_dir: Path | None = None) -> Path:
    if edf.empty:
        raise ValueError("No transactions yet - import a statement first.")
    _register_fonts()
    lay = LAYOUTS.get(layout or cfg.report.layout, LAYOUTS["phone"])
    page_w, page_h = lay["size"]
    margin = lay["margin"]
    width = page_w - 2 * margin
    chart_w = min(width, lay["chart_max"])
    st = _styles()
    f = _Fmt()

    cov = coverage(edf, imports)
    data_start = min(iv[0][0] for iv in cov.values())
    data_end = max(iv[-1][1] for iv in cov.values())
    if period.end < data_start or period.start > data_end:
        raise ValueError(f"No data for {period.label}: your statements cover "
                         f"{fmt_date(data_start)} to {fmt_date(data_end)}.")

    cmp = an.compare(edf, period, data_start, data_end)
    cur, prev, ly = cmp.cur, cmp.prev, cmp.ly
    rec = an.recurring(edf, as_of=cmp.end)
    budgets = an.budget_table(cur, an.load_budgets(cfg.budgets_csv))
    notes = an.insights(cmp, edf, rec, budgets, cfg.insights.spike_ratio, cfg.insights.spike_min_amount)
    accounts = sorted(cur.rows["account"].unique()) or sorted(edf["account"].unique())

    story: list = []

    # ---- header
    story.append(Paragraph("MONEY REPORT", st["kicker"]))
    story.append(Paragraph(escape(period.label), st["h1"]))
    span = f"{fmt_date(cmp.start)} – {fmt_date(cmp.end)}"
    story.append(Paragraph(f"{escape(', '.join(account_label(a) for a in accounts))} · {span}", st["sub"]))
    if cmp.partial:
        story.append(Paragraph(
            f"Statements cover only part of this period, so comparisons use the same days of earlier periods.",
            st["note"]))
    story.append(Spacer(1, 10))

    # ---- stat tiles
    def delta(cur_v, prev_v, label, good_up):
        if prev_v is None:
            return ""
        ch = an.change(cur_v, prev_v)
        if ch is None:
            return ""
        if abs(ch) < 0.02:
            return f"about the same as {escape(label)}"
        good = (ch > 0) == good_up
        word = "more" if ch > 0 else "less"
        return f'<font color="{GOOD_HEX if good else BAD_HEX}">{abs(ch) * 100:.0f}% {word}</font> than {escape(label)}'

    def rate_delta():
        if prev is None or prev.rate is None or cur.rate is None:
            return ""
        d = (cur.rate - prev.rate) * 100
        if abs(d) < 1:
            return f"about the same as {escape(cmp.prev_label)}"
        color = GOOD_HEX if d > 0 else BAD_HEX
        return f'<font color="{color}">{abs(d):.0f} pts {"higher" if d > 0 else "lower"}</font> than {escape(cmp.prev_label)}'

    p_lab = cmp.prev_label
    saved_sub = " · ".join(x for x in (f"{cur.rate * 100:.0f}% of money in" if cur.rate is not None else "",
                                           rate_delta()) if x)
    tiles = [
        ("Money in", f.money(cur.income), delta(cur.income, prev.income if prev else None, p_lab, True)),
        ("Spent", f.money(cur.spend), delta(cur.spend, prev.spend if prev else None, p_lab, False)),
        ("Saved", f.money(cur.net), saved_sub),
        ("Invested", f.money(cur.invest), delta(cur.invest, prev.invest if prev else None, p_lab, True)),
    ]
    tiles = [(a, b, c or "&nbsp;") for a, b, c in tiles]
    cells = [[Paragraph(a, st["tile_label"]), Paragraph(b, st["tile_value"]), Paragraph(c, st["tile_delta"])]
             for a, b, c in tiles]
    gap = 6
    tw = (width - gap) / 2
    tile_tbl = Table([[cells[0], "", cells[1]], ["", "", ""], [cells[2], "", cells[3]]],
                     colWidths=[tw, gap, tw], rowHeights=[None, gap, None])
    tile_tbl.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (0, 0), TILE), ("BACKGROUND", (2, 0), (2, 0), TILE),
        ("BACKGROUND", (0, 2), (0, 2), TILE), ("BACKGROUND", (2, 2), (2, 2), TILE),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 8), ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 7), ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
        ("LEFTPADDING", (1, 0), (1, -1), 0), ("RIGHTPADDING", (1, 0), (1, -1), 0),
        ("TOPPADDING", (0, 1), (-1, 1), 0), ("BOTTOMPADDING", (0, 1), (-1, 1), 0),
    ]))
    story.append(tile_tbl)
    extra = []
    if ly is not None:
        ch = an.change(cur.spend, ly.spend)
        extra.append(f"Same period last year ({escape(cmp.ly_label)}): spent {f.money(ly.spend)}"
                     + (f" ({f.pct_change(ch)})" if ch is not None else "") + f", saved {f.money(ly.net)}.")
    bal = an.balance_series(edf, cmp.start, cmp.end)
    if not bal.empty:
        held = an.account_balances(edf, cmp.start, cmp.end).sum()
        extra.append(f"Account balance: {f.money(held['opening'])} → {f.money(held['closing'])}.")
    for line in extra:
        story.append(Spacer(1, 5))
        story.append(Paragraph(line, st["note"]))

    # ---- highlights
    if notes:
        story.append(Paragraph("Highlights", st["h2"]))
        for n in notes[:7]:
            story.append(Paragraph(escape(n).replace("Rs ", f.rupee).replace("₹", f.rupee), st["bullet"],
                                   bulletText="•"))

    def section(title: str, flowables: list) -> None:
        if not flowables:
            return
        story.append(CondPageBreak(90))
        head = [Paragraph(escape(title), st["h2"]), flowables[0]]
        story.append(KeepTogether(head))
        story.extend(flowables[1:])

    # ---- where the money went
    cats_s = cur.by_category
    positive = cats_s[cats_s > 0]
    if not positive.empty:
        top = list(positive.items())[:9]
        rest = positive.iloc[9:]
        if not rest.empty:
            top.append((f"Other ({len(rest)})", float(rest.sum())))
        png = charts.ranked_bars(top, chart_w)
        rows = [[Paragraph("Category", st["th"]), Paragraph("Amount", st["th_r"]), Paragraph("Share", st["th_r"]),
                 Paragraph("Change", st["th_r"])]]
        colors_extra = []
        for i, (cat, amt) in enumerate(cats_s.items(), start=1):
            pv = float(prev.by_category.get(cat, 0.0)) if prev is not None else None
            ch = an.change(amt, pv) if pv is not None else None
            share = f"{amt / cur.spend * 100:.0f}%" if cur.spend > 0 and amt > 0 else ""
            rows.append([Paragraph(escape(cat), st["cell"]), f.money(amt), share, f.pct_change(ch)])
            if ch is not None and abs(ch) >= 0.1:
                colors_extra.append(("TEXTCOLOR", (3, i), (3, i), _C(BAD_HEX if ch > 0 else GOOD_HEX)))
        rows.append([Paragraph("Total spent", st["th"]), f.money(cur.spend), "", f.pct_change(
            an.change(cur.spend, prev.spend) if prev else None)])
        n = len(rows) - 1
        colors_extra += [("FONT", (0, n), (-1, n), _SB, 9.5), ("LINEABOVE", (0, n), (-1, n), 0.6, AXIS)]
        flow = [_png_image(png, chart_w)] if png else []
        if prev is not None:
            flow += [Spacer(1, 6), Paragraph(f"Change compared with {escape(cmp.prev_label)}.", st["small"])]
        flow += [Spacer(1, 4), _table(rows, [width * 0.44, width * 0.24, width * 0.14, width * 0.18], {1, 2, 3},
                                      extra=colors_extra)]
        section("Where your money went", flow)

    # ---- change vs previous period
    if prev is not None:
        keys = set(positive.index) | set(prev.by_category[prev.by_category > 0].index)
        items = sorted(((k, float(prev.by_category.get(k, 0.0)), float(cur.by_category.get(k, 0.0))) for k in keys),
                       key=lambda t: max(t[1], t[2]), reverse=True)[:8]
        items = [(k, max(p, 0), max(c, 0)) for k, p, c in items]
        png = charts.dumbbell(items, cmp.prev_label, period.short if not cmp.partial else "This period", chart_w)
        if png:
            section(f"Compared with {cmp.prev_label}", [_png_image(png, chart_w)])

    # ---- budgets
    if not budgets.empty:
        rows = [[Paragraph("Category", st["th"]), Paragraph("Spent", st["th_r"]), Paragraph("Budget", st["th_r"]),
                 Paragraph("Used", st["th_r"])]]
        extra_style = []
        for i, r in enumerate(budgets.itertuples(index=False), start=1):
            label = f"{r.used * 100:.0f}%"
            if r.used > 1:
                label += " over"
                extra_style.append(("TEXTCOLOR", (3, i), (3, i), _C(BAD_HEX)))
            rows.append([Paragraph(escape(r.category), st["cell"]), f.money(r.spent), f.money(r.budget), label])
        section("Budget", [_table(rows, [width * 0.4, width * 0.2, width * 0.2, width * 0.2], {1, 2, 3},
                                  extra=extra_style)])

    # ---- trend
    months_df = an.monthly(edf, cmp.end, 12, data_start)
    if len(months_df) >= 2:
        mlist = list(months_df["start"])
        emph = {i for i, m in enumerate(mlist) if cmp.start <= m + timedelta(days=27) and m <= cmp.end}
        png1 = charts.in_out_columns(mlist, list(months_df["income"]), list(months_df["spend"]), chart_w, emph)
        png2 = charts.net_columns(mlist, list(months_df["net"]), chart_w, emph)
        flow = []
        if png1:
            flow.append(_png_image(png1, chart_w))
        if png2:
            flow += [Spacer(1, 8), Paragraph("Saved each month (money in minus spent)", st["note"]), Spacer(1, 2),
                     _png_image(png2, chart_w)]
        avg_spend = months_df["spend"].mean()
        flow += [Spacer(1, 4), Paragraph(
            f"Average monthly spending over these {len(months_df)} months: {f.money(avg_spend)}. "
            "Investments and transfers between your own accounts are not counted as spending.", st["small"])]
        section(f"Last {len(months_df)} months", flow)

    # ---- income
    if not cur.income_by_category.empty:
        rows = [[Paragraph("Source", st["th"]), Paragraph("Amount", st["th_r"]), Paragraph("Share", st["th_r"])]]
        for cat, amt in cur.income_by_category.items():
            share = f"{amt / cur.income * 100:.0f}%" if cur.income > 0 and amt > 0 else ""
            rows.append([Paragraph(escape(cat), st["cell"]), f.money(amt), share])
        flow = [_table(rows, [width * 0.56, width * 0.26, width * 0.18], {1, 2})]
        payers = cur.rows[(cur.rows["kind"] == "income") & (cur.rows["credit"] > 0)]
        if not payers.empty:
            g = payers.groupby("counterparty_key").agg(name=("counterparty", "first"), amt=("credit", "sum"),
                                                       n=("txn_id", "count"))
            g = g.sort_values("amt", ascending=False).head(5)
            prow = [[Paragraph("Who paid you", st["th"]), Paragraph("Times", st["th_r"]),
                     Paragraph("Amount", st["th_r"])]]
            for r in g.itertuples(index=False):
                prow.append([Paragraph(escape(_title(r.name)), st["cell"]), str(r.n), f.money(r.amt)])
            flow += [Spacer(1, 10), _table(prow, [width * 0.56, width * 0.16, width * 0.28], {1, 2})]
        section("Where your money came from", flow)

    # ---- top payees
    tp = an.top_counterparties(cur.rows, 10)
    if not tp.empty:
        rows = [[Paragraph("Paid to", st["th"]), Paragraph("Times", st["th_r"]), Paragraph("Amount", st["th_r"])]]
        for r in tp.itertuples(index=False):
            cell = [Paragraph(escape(_title(r.name)), st["cell"]), Paragraph(escape(r.category), st["cell_sub"])]
            rows.append([cell, str(r.count), f.money(r.amount)])
        section("Top payees", [_table(rows, [width * 0.6, width * 0.14, width * 0.26], {1, 2})])

    # ---- recurring
    if not rec.empty:
        active = rec[rec["active"]].head(12)
        stopped = rec[~rec["active"] & (rec["last"] >= cmp.end - timedelta(days=120))].head(4)
        rows = [[Paragraph("Payment", st["th"]), Paragraph("Each", st["th_r"]), Paragraph("Per year", st["th_r"])]]
        for r in active.itertuples(index=False):
            sub = f"{r.cadence}{' (varies)' if r.variable else ''} · next ~{fmt_date(r.next_due, with_year=False)}"
            rows.append([[Paragraph(escape(_title(r.name)), st["cell"]), Paragraph(escape(sub), st["cell_sub"])],
                         f.money(r.amount), f.money(r.annual)])
        extra_style = []
        for r in stopped.itertuples(index=False):
            sub = f"{r.cadence} · last paid {fmt_date(r.last)} – stopped?"
            rows.append([[Paragraph(escape(_title(r.name)), st["cell"]), Paragraph(escape(sub), st["cell_sub"])],
                         f.money(r.amount), "-"])
            extra_style.append(("TEXTCOLOR", (0, len(rows) - 1), (-1, len(rows) - 1), MUTED))
        total = float(active["annual"].sum())
        rows.append([Paragraph("Total of active recurring payments", st["th"]), "", f.money(total)])
        n = len(rows) - 1
        extra_style += [("FONT", (0, n), (-1, n), _SB, 9.5), ("LINEABOVE", (0, n), (-1, n), 0.6, AXIS)]
        flow = [_table(rows, [width * 0.56, width * 0.2, width * 0.24], {1, 2}, extra=extra_style),
                Spacer(1, 4),
                Paragraph("Detected automatically: same payee, similar amount, regular rhythm.", st["small"])]
        section("Recurring payments", flow)

    # ---- largest one-off payments (recurring ones are listed above)
    big = an.largest(cur.rows, cfg.insights.large_txn_count, exclude_keys=set(rec["key"]) if not rec.empty else None)
    if not big.empty:
        multi_year = cmp.start.year != cmp.end.year
        rows = [[Paragraph("Date", st["th"]), Paragraph("Payment", st["th"]), Paragraph("Amount", st["th_r"])]]
        for r in big.itertuples(index=False):
            cell = [Paragraph(escape(_title(r.counterparty) or r.narration[:30]), st["cell"]),
                    Paragraph(escape(r.category), st["cell_sub"])]
            when = date.fromisoformat(r.date)
            rows.append([f"{when.day} {when:%b}" + (f" ’{when:%y}" if multi_year else ""), cell, f.money(r.debit)])
        section("Largest one-off payments", [_table(rows, [width * 0.2, width * 0.54, width * 0.26], {2})])

    # ---- balance: daily for short periods, month-end points for long ones
    if not bal.empty and (cmp.end - cmp.start).days >= 14:
        long_span = (cmp.end - cmp.start).days > 92
        series = bal
        if long_span:
            series = bal.groupby(bal["date"].dt.to_period("M")).tail(1)
        png = charts.balance_line(list(series["date"].dt.to_pydatetime()), list(series["balance"]), chart_w,
                                  monthly=long_span)
        if png:
            title = "Balance at each month end" if long_span else "Account balance"
            section(title, [_png_image(png, chart_w)])

    # ---- tax helper (yearly reports)
    if period.kind in ("fy", "year"):
        items = an.tax_summary(cur.rows)
        if items:
            rows = []
            for label, amt, note in items:
                rows.append([[Paragraph(escape(label), st["cell"]), Paragraph(escape(note), st["cell_sub"])],
                             f.money(amt)])
            section("Tax-relevant totals", [
                _table(rows, [width * 0.7, width * 0.3], {1}, header=False),
                Spacer(1, 4),
                Paragraph("Indicative only, from this account's transactions. Verify with Form 16, 26AS and AIS "
                          "before filing; most deductions apply only under the old tax regime.", st["small"]),
            ])

    # ---- data health
    health = []

    def of(acct: str) -> str:
        return f"{account_label(acct)}, " if len(cov) > 1 else ""

    for acct, ivs in sorted(cov.items()):
        spans = ", ".join(f"{fmt_date(a)} – {fmt_date(b)}" for a, b in ivs)
        health.append(f"{account_label(acct)}: statements cover {spans}.")
    for acct, a, b in missing_statements(edf, imports):
        health.append(f'<font color="{BAD_HEX}">Missing statement:</font> {of(acct)}{fmt_date(a)} – {fmt_date(b)}. '
                      "Import it so totals are complete.")
    gaps = [g for g in balance_gaps(edf) if not g.same_day]
    if gaps:
        for g in gaps[:3]:
            health.append(f'<font color="{BAD_HEX}">Balance jump:</font> {of(g.account)}between {fmt_date(g.after_date)} and '
                          f"{fmt_date(g.at_date)} ({f.money(g.missing_net, signed=True)} unaccounted) – "
                          "a statement for this stretch is probably missing.")
    loose = unchecked(imports)
    for acct in loose:
        health.append(f'<font color="{BAD_HEX}">Not checked:</font> a statement of {account_label(acct)} has nothing to '
                      "check its amounts against.")
    if not gaps and not loose:
        health.append(f'<font color="{GOOD_HEX}">Verified:</font> every transaction reconciles with the running '
                      "balance printed by the bank, so nothing is missing or counted twice.")
    src = cur.rows.groupby("category_source")["debit"].sum()
    total_out = float(cur.rows["debit"].sum())
    if total_out > 0:
        by = {k: float(v) / total_out for k, v in src.items()}
        labelled = [("rule", "by rules"), ("user", "by your labels"), ("override", "by your corrections"),
                    ("owner", "as your own transfers"), ("llm", "by the local AI"),
                    ("heuristic", "as payments to people"), ("none", "not yet categorised")]
        parts = [f"{by[k] * 100:.0f}% {text}" for k, text in labelled if by.get(k, 0) >= 0.005]
        health.append(f"Money out categorised: {', '.join(parts)}.")
    health.append(f"Generated {fmt_date(today)} on this computer. Your bank data never left it.")
    section("Data health", [Paragraph(h, st["note"]) for h in health[:1]]
            + [x for h in health[1:] for x in (Spacer(1, 4), Paragraph(h, st["note"]))])

    # ---- render
    out_dir = out_dir or cfg.reports_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"Money report {_slug(period)}.pdf"

    def decorate(canvas, doc):
        canvas.saveState()
        canvas.setFont(_REG, 7)
        canvas.setFillColor(MUTED)
        canvas.drawString(margin, margin * 0.55, f"fintrack · {period.short}")
        canvas.drawRightString(page_w - margin, margin * 0.55, f"{doc.page}")
        canvas.restoreState()

    tmp = out_path.with_suffix(".tmp.pdf")
    doc = BaseDocTemplate(str(tmp), pagesize=(page_w, page_h), leftMargin=margin, rightMargin=margin,
                          topMargin=margin, bottomMargin=margin * 1.4, title=f"Money report - {period.label}",
                          author="fintrack", subject="Personal finance report", creator="fintrack")
    frame = Frame(margin, margin * 1.4, width, page_h - margin * 2.4, id="body",
                  leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)
    doc.addPageTemplates([PageTemplate(id="page", frames=[frame], onPage=decorate)])
    doc.build(story)
    tmp.replace(out_path)
    if cfg.report.latest_copy and out_dir == cfg.reports_dir:
        try:
            shutil.copyfile(out_path, out_dir / "Latest report.pdf")
        except PermissionError:
            pass  # open in a viewer; the dated file is still written
    return out_path
