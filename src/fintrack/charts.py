"""Charts for the PDF report (matplotlib -> 300 dpi PNG placed 1:1 in the PDF).

Design rules (from the data-viz guidance):
- ranked horizontal bars in ONE hue for categories (no pies / donuts)
- thin marks, 4px-style rounded data-ends that stay square at the baseline
- hairline, solid, recessive gridlines; text in ink colours, never the series colour
- a legend whenever 2+ series are drawn; values labelled selectively
- colour pairs validated for colour-blind separation (blue/orange, blue/red, blue 250/450)
"""

from __future__ import annotations

import io
from datetime import date

import matplotlib

matplotlib.use("Agg")

import matplotlib.dates as mdates  # noqa: E402
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.font_manager import FontProperties  # noqa: E402
from matplotlib.lines import Line2D  # noqa: E402
from matplotlib.patches import PathPatch  # noqa: E402
from matplotlib.path import Path as MPath  # noqa: E402
from matplotlib.textpath import TextPath  # noqa: E402
from matplotlib.ticker import FuncFormatter, MaxNLocator  # noqa: E402

from .fonts import font_set  # noqa: E402
from .util import fmt_compact, fmt_inr  # noqa: E402

INK = "#0b0b0b"
INK2 = "#52514e"
MUTED = "#898781"
GRID = "#e1e0d9"
AXIS = "#c3c2b7"
SURFACE = "#ffffff"
BLUE = "#2a78d6"  # series 1 / accent
BLUE_LIGHT = "#86b6ef"  # blue step 250 - "before" in comparisons
ORANGE = "#eb6834"  # series 2
RED = "#e34948"  # diverging negative pole
CONNECTOR = "#d3d1c7"
DPI = 300
FS = 8.0  # chart text size in points (rendered 1:1)


def _fp(weight: str = "regular", size: float = FS) -> FontProperties:
    fs = font_set()
    return FontProperties(fname=fs.semibold if weight == "semibold" else fs.regular, size=size)


def _money(v: float) -> str:
    fs = font_set()
    return fmt_compact(v, symbol=fs.rupee, minus=fs.minus)


def _text_w(text: str, size: float = FS, weight: str = "regular") -> float:
    if not text:
        return 0.0
    return TextPath((0, 0), text, size=size, prop=_fp(weight, size)).get_extents().width


def _figure(width: float, height: float, left: float, right: float, top: float, bottom: float):
    fig = plt.figure(figsize=(width / 72, height / 72), dpi=DPI)
    fig.patch.set_facecolor(SURFACE)
    ax = fig.add_axes([left / width, bottom / height, (width - left - right) / width, (height - top - bottom) / height])
    ax.set_facecolor(SURFACE)
    for spine in ax.spines.values():
        spine.set_visible(False)
    ax.tick_params(length=0, colors=MUTED, labelsize=FS, pad=3)
    return fig, ax


def _style_ticks(ax, color: str = MUTED, bold: set[int] | None = None, axis: str = "both") -> None:
    labels = []
    if axis in ("both", "x"):
        labels += list(enumerate(ax.get_xticklabels()))
    if axis in ("both", "y"):
        labels += [(None, lb) for lb in ax.get_yticklabels()]
    for i, lb in labels:
        weight = "semibold" if bold and i in bold else "regular"
        lb.set_fontproperties(_fp(weight))
        lb.set_color(INK if weight == "semibold" else color)


def _png(fig) -> bytes:
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=DPI, facecolor=SURFACE)
    plt.close(fig)
    return buf.getvalue()


def _per_pt(ax) -> tuple[float, float]:
    """Data units per point along x and y (limits must already be final)."""
    fig = ax.figure
    pos = ax.get_position()
    w_pt = pos.width * fig.get_figwidth() * 72
    h_pt = pos.height * fig.get_figheight() * 72
    (x0, x1), (y0, y1) = ax.get_xlim(), ax.get_ylim()
    return abs(x1 - x0) / w_pt, abs(y1 - y0) / h_pt


_CODES = [MPath.MOVETO, MPath.LINETO, MPath.CURVE3, MPath.CURVE3, MPath.LINETO,
          MPath.CURVE3, MPath.CURVE3, MPath.LINETO, MPath.CLOSEPOLY]


def _hbar(ax, y: float, value: float, thickness: float, color: str, r_pt: float = 2.2) -> None:
    if value <= 0:
        return
    px, py = _per_pt(ax)
    rx, ry = min(r_pt * px, value / 2), min(r_pt * py, thickness / 2)
    y0, y1, x1 = y - thickness / 2, y + thickness / 2, value
    verts = [(0, y0), (x1 - rx, y0), (x1, y0), (x1, y0 + ry), (x1, y1 - ry), (x1, y1), (x1 - rx, y1), (0, y1), (0, y0)]
    ax.add_patch(PathPatch(MPath(verts, _CODES), facecolor=color, edgecolor="none", lw=0, zorder=3))


def _vbar(ax, x: float, value: float, width: float, color: str, r_pt: float = 2.2) -> None:
    if value == 0:
        return
    px, py = _per_pt(ax)
    s = 1 if value > 0 else -1
    rx, ry = min(r_pt * px, width / 2), min(r_pt * py, abs(value) / 2)
    x0, x1, y1 = x - width / 2, x + width / 2, value
    verts = [(x0, 0), (x0, y1 - s * ry), (x0, y1), (x0 + rx, y1), (x1 - rx, y1), (x1, y1), (x1, y1 - s * ry),
             (x1, 0), (x0, 0)]
    ax.add_patch(PathPatch(MPath(verts, _CODES), facecolor=color, edgecolor="none", lw=0, zorder=3))


def _money_axis(ax, vmin: float, vmax: float, axis: str = "y") -> tuple[float, float]:
    """Clean ticks; full numbers under 10,000, compact above (one style per axis)."""
    loc = MaxNLocator(nbins=5, steps=[1, 2, 2.5, 5, 10], min_n_ticks=4)
    ticks = loc.tick_values(min(0.0, vmin), max(vmax, 1.0))
    lo = min(0.0, ticks[0]) if vmin < 0 else 0.0
    hi = ticks[-1] if ticks[-1] >= vmax else vmax
    big = max(abs(lo), abs(hi)) >= 10_000
    fs = font_set()

    def fmt(v, _pos):
        if abs(v) < 1e-9:
            return "0"
        return _money(v) if big else fmt_inr(v, symbol=fs.rupee, minus=fs.minus)

    target = ax.yaxis if axis == "y" else ax.xaxis
    target.set_major_locator(MaxNLocator(nbins=5, steps=[1, 2, 2.5, 5, 10], min_n_ticks=4))
    target.set_major_formatter(FuncFormatter(fmt))
    return lo, hi


def _legend(ax, entries: list[tuple[str, str, str]], y: float = 1.0) -> None:
    """entries: (label, color, 'square'|'dot')."""
    handles = []
    for label, color, shape in entries:
        handles.append(Line2D([0], [0], marker="s" if shape == "square" else "o", linestyle="none",
                              markerfacecolor=color, markeredgecolor=SURFACE, markeredgewidth=0.8,
                              markersize=6.5, label=label))
    leg = ax.legend(handles=handles, loc="lower left", bbox_to_anchor=(0, y), ncol=len(handles), frameon=False,
                    prop=_fp(), handletextpad=0.3, columnspacing=1.4, borderaxespad=0.3, borderpad=0)
    for t in leg.get_texts():
        t.set_color(INK2)


def _month_labels(months: list[date]) -> list[str]:
    out = []
    for i, m in enumerate(months):
        lab = m.strftime("%b")
        if i == 0 or m.month == 1:
            lab += f"\n{m:%Y}"
        out.append(lab)
    return out


# --------------------------------------------------------------------------- charts

def ranked_bars(items: list[tuple[str, float]], width: float, color: str = BLUE) -> bytes | None:
    """Where the money went: one bar per category, largest first, value at the tip."""
    items = [(n, v) for n, v in items if v > 0]
    if not items:
        return None
    n, row, pad = len(items), 17.0, 3.0
    values = [_money(v) for _, v in items]
    label_w = min(max(_text_w(name) for name, _ in items) + 8, width * 0.45)
    value_w = max(_text_w(t) for t in values) + 8
    fig, ax = _figure(width, n * row + 2 * pad, label_w, value_w, pad, pad)
    ax.set_xlim(0, max(v for _, v in items))
    ax.set_ylim(n - 0.5, -0.5)
    for i, (_, v) in enumerate(items):
        _hbar(ax, i, v, 0.56, color)
        ax.annotate(values[i], (v, i), xytext=(4, 0), textcoords="offset points", va="center", ha="left",
                    fontproperties=_fp(), color=INK, annotation_clip=False)
    ax.set_yticks(range(n))
    ax.set_yticklabels([name for name, _ in items])
    ax.set_xticks([])
    _style_ticks(ax, color=INK2, axis="y")
    ax.axvline(0, color=AXIS, lw=0.6, zorder=4)
    return _png(fig)


def dumbbell(items: list[tuple[str, float, float]], prev_label: str, cur_label: str, width: float) -> bytes | None:
    """Before -> after per category: light dot = earlier period, dark dot = this period."""
    if not items:
        return None
    n, row, top, bottom = len(items), 18.0, 20.0, 16.0
    values = [_money(c) for _, _, c in items]
    label_w = min(max(_text_w(name) for name, _, _ in items) + 8, width * 0.42)
    value_w = max(_text_w(t) for t in values) + 10
    fig, ax = _figure(width, n * row + top + bottom, label_w, value_w, top, bottom)
    vmax = max(max(p, c) for _, p, c in items)
    lo, hi = _money_axis(ax, 0, vmax, axis="x")
    ax.set_xlim(0, hi)
    ax.set_ylim(n - 0.5, -0.5)
    ax.xaxis.grid(True, color=GRID, lw=0.5)
    ax.set_axisbelow(True)
    for i, (_, p, c) in enumerate(items):
        ax.plot([p, c], [i, i], color=CONNECTOR, lw=1.6, solid_capstyle="round", zorder=2)
        ax.scatter([p], [i], s=42, color=BLUE_LIGHT, edgecolors=SURFACE, linewidths=1.5, zorder=3)
        ax.scatter([c], [i], s=42, color=BLUE, edgecolors=SURFACE, linewidths=1.5, zorder=4)
        ax.annotate(values[i], (max(p, c), i), xytext=(7, 0), textcoords="offset points", va="center",
                    ha="left", fontproperties=_fp(), color=INK, annotation_clip=False)
    ax.set_yticks(range(n))
    ax.set_yticklabels([name for name, _, _ in items])
    _style_ticks(ax, color=INK2, axis="y")
    _style_ticks(ax, color=MUTED, axis="x")
    _legend(ax, [(prev_label, BLUE_LIGHT, "dot"), (cur_label, BLUE, "dot")], y=1.0)
    return _png(fig)


def in_out_columns(months: list[date], money_in: list[float], money_out: list[float], width: float,
                   emphasize: set[int] | None = None) -> bytes | None:
    """Monthly income vs spending: two series -> blue/orange + legend."""
    if not months or (max(money_in + [0]) <= 0 and max(money_out + [0]) <= 0):
        return None
    n = len(months)
    fig, ax = _figure(width, 150.0, 34.0, 4.0, 20.0, 24.0)
    lo, hi = _money_axis(ax, 0, max(money_in + money_out))
    ax.set_xlim(-0.6, n - 0.4)
    ax.set_ylim(0, hi)
    px, _ = _per_pt(ax)
    bar = min(0.36, 9.0 * px)
    gap = 1.5 * px
    for i in range(n):
        _vbar(ax, i - (bar + gap) / 2, money_in[i], bar, BLUE)
        _vbar(ax, i + (bar + gap) / 2, money_out[i], bar, ORANGE)
    ax.yaxis.grid(True, color=GRID, lw=0.5)
    ax.set_axisbelow(True)
    ax.axhline(0, color=AXIS, lw=0.6, zorder=4)
    ax.set_xticks(range(n))
    ax.set_xticklabels(_month_labels(months))
    _style_ticks(ax, bold=emphasize, axis="x")
    _style_ticks(ax, axis="y")
    _legend(ax, [("Money in", BLUE, "square"), ("Spent", ORANGE, "square")], y=1.02)
    return _png(fig)


def net_columns(months: list[date], net: list[float], width: float, emphasize: set[int] | None = None) -> bytes | None:
    """Saved (blue, up) or overspent (red, down) each month - a diverging measure."""
    if not months or all(abs(v) < 1 for v in net):
        return None
    n = len(months)
    has_neg, has_pos = any(v < 0 for v in net), any(v > 0 for v in net)
    top = 20.0 if has_neg and has_pos else 8.0
    fig, ax = _figure(width, 140.0, 34.0, 4.0, top, 24.0)
    lo, hi = _money_axis(ax, min(net + [0]), max(net + [0]))
    pad = (hi - lo) * 0.08
    ax.set_ylim(lo - (pad if lo < 0 else 0), hi + pad)
    ax.set_xlim(-0.6, n - 0.4)
    px, _ = _per_pt(ax)
    bar = min(0.5, 11.0 * px)
    for i, v in enumerate(net):
        _vbar(ax, i, v, bar, BLUE if v >= 0 else RED)
    last = net[-1]
    ax.annotate(_money(last), (n - 1, last), xytext=(0, 3 if last >= 0 else -3), textcoords="offset points",
                ha="center", va="bottom" if last >= 0 else "top", fontproperties=_fp(), color=INK,
                annotation_clip=False)
    ax.yaxis.grid(True, color=GRID, lw=0.5)
    ax.set_axisbelow(True)
    ax.axhline(0, color=AXIS, lw=0.7, zorder=4)
    ax.set_xticks(range(n))
    ax.set_xticklabels(_month_labels(months))
    _style_ticks(ax, bold=emphasize, axis="x")
    _style_ticks(ax, axis="y")
    if has_neg and has_pos:
        _legend(ax, [("Saved", BLUE, "square"), ("Overspent", RED, "square")], y=1.02)
    return _png(fig)


def balance_line(dates: list, balances: list[float], width: float, monthly: bool = False) -> bytes | None:
    """Single series, so no legend box. Daily end-of-day balances for short periods,
    month-end balances (with markers) for long ones - the trend, not the salary sawtooth."""
    if len(dates) < 2:
        return None
    end_label = _money(balances[-1])
    fig, ax = _figure(width, 120.0, 34.0, _text_w(end_label) + 12, 8.0, 24.0 if monthly else 16.0)
    vmin, vmax = min(balances), max(balances)
    span = max(vmax - vmin, abs(vmax) * 0.05, 1.0)
    ax.set_ylim(min(0.0, vmin - span * 0.1) if vmin < 0 else max(0.0, vmin - span * 0.25), vmax + span * 0.15)
    pad = (dates[-1] - dates[0]) * 0.02
    ax.set_xlim(dates[0] - pad, dates[-1] + pad)
    _money_axis(ax, *ax.get_ylim())
    ax.plot(dates, balances, color=BLUE, lw=1.5, solid_joinstyle="round", solid_capstyle="round", zorder=3)
    if monthly:
        ax.scatter(dates, balances, s=20, color=BLUE, edgecolors=SURFACE, linewidths=1.2, zorder=4)
    ax.scatter([dates[-1]], [balances[-1]], s=34, color=BLUE, edgecolors=SURFACE, linewidths=1.5, zorder=5,
               clip_on=False)
    ax.annotate(end_label, (dates[-1], balances[-1]), xytext=(6, 0), textcoords="offset points", va="center",
                ha="left", fontproperties=_fp(), color=INK, annotation_clip=False)
    if monthly:
        step = max(1, round(len(dates) / 6))
        ax.set_xticks(dates[::step])
        ax.set_xticklabels(_month_labels([d.date() if hasattr(d, "date") else d for d in dates[::step]]))
    else:
        ax.xaxis.set_major_locator(mdates.DayLocator(bymonthday=[1, 8, 15, 22]))
        ax.xaxis.set_major_formatter(FuncFormatter(lambda v, _p: f"{mdates.num2date(v).day} {mdates.num2date(v):%b}"))
    ax.yaxis.grid(True, color=GRID, lw=0.5)
    ax.set_axisbelow(True)
    _style_ticks(ax)
    return _png(fig)
