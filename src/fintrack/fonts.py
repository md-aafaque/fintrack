"""Pick one sans-serif font for charts and PDF text, and check it can draw ₹."""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path


@dataclass(frozen=True)
class FontSet:
    regular: str
    semibold: str
    rupee: str  # "₹" if the font has the glyph, else "Rs "
    minus: str  # typographic minus if available


def _covers(path: str, chars: str) -> set[str]:
    from fontTools.ttLib import TTFont

    cmap = TTFont(path, lazy=True, fontNumber=0)["cmap"].getBestCmap() or {}
    return {c for c in chars if ord(c) in cmap}


@lru_cache(maxsize=1)
def font_set() -> FontSet:
    import matplotlib

    win = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    mpl = Path(matplotlib.get_data_path()) / "fonts" / "ttf"
    candidates = [
        (win / "segoeui.ttf", win / "seguisb.ttf"),  # Windows system UI font
        (win / "segoeui.ttf", win / "segoeuib.ttf"),
        (mpl / "DejaVuSans.ttf", mpl / "DejaVuSans-Bold.ttf"),  # ships with matplotlib
    ]
    for regular, semibold in candidates:
        if regular.is_file() and semibold.is_file():
            have = _covers(str(regular), "\u20b9\u2212")
            return FontSet(
                regular=str(regular),
                semibold=str(semibold),
                rupee="\u20b9" if "\u20b9" in have else "Rs ",
                minus="\u2212" if "\u2212" in have else "-",
            )
    raise RuntimeError("No usable TrueType font found for reports.")
