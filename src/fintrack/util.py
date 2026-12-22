"""Shared helpers: money/date parsing, Indian number formatting, safe CSV IO."""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
import time
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import pandas as pd

RUPEE = "₹"
MINUS = "−"  # typographic minus, used in the PDF report
_WS = re.compile(r"\s+")


class FileLockedError(RuntimeError):
    """A data file could not be written - usually because it is open in Excel."""


def norm_space(value: Any) -> str:
    """Collapse all whitespace (including newlines inside PDF cells) to single spaces."""
    if value is None:
        return ""
    if isinstance(value, float) and value != value:  # NaN
        return ""
    return _WS.sub(" ", str(value)).strip()


# --------------------------------------------------------------------------- amounts

_DRCR_SUFFIX = re.compile(r"\(?(?<![a-z])(cr|dr)\.?\)?\s*$", re.I)
_DRCR_PREFIX = re.compile(r"^\(?(cr|dr)\.?\)?(?![a-z])", re.I)
_CURRENCY = re.compile(r"(₹|rs\.?|inr)", re.I)
_NUMBER = re.compile(r"^[-+]?(\d+\.?\d*|\.\d+)$")
_EMPTY_TOKENS = {"", "-", "--", "nan", "none", "null", "na", "n/a"}


def to_paise(d: Decimal) -> int:
    return int((d * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def parse_amount(value: Any) -> tuple[int | None, str | None]:
    """Parse a money cell into signed integer paise.

    Handles Indian digit grouping (1,23,456.78), currency symbols, trailing or
    leading Dr/Cr tags, parentheses for negatives and Excel numbers.
    Returns (paise, marker) where marker is 'dr'/'cr' when the cell carried a tag;
    (None, None) when the cell is empty or not a number.
    """
    if value is None or isinstance(value, bool):
        return None, None
    if isinstance(value, (int, float, Decimal)):
        if isinstance(value, float) and value != value:
            return None, None
        return to_paise(Decimal(str(value))), None
    s = str(value).strip()
    if s.lower() in _EMPTY_TOKENS:
        return None, None
    marker = None
    m = _DRCR_SUFFIX.search(s)
    if m:
        marker, s = m.group(1).lower(), s[: m.start()]
    else:
        m = _DRCR_PREFIX.match(s)
        if m:
            marker, s = m.group(1).lower(), s[m.end():]
    s = _CURRENCY.sub("", s).replace(",", "").replace(" ", "").strip()
    negative = False
    if s.startswith("(") and s.endswith(")"):
        negative, s = True, s[1:-1]
    if s.endswith("-") and len(s) > 1:  # "1234.00-" style
        negative, s = not negative, s[:-1]
    if not _NUMBER.match(s):
        return None, None
    try:
        d = Decimal(s)
    except InvalidOperation:
        return None, None
    return to_paise(-d if negative else d), marker


def paise_to_float(p: int | None) -> float | None:
    return None if p is None else p / 100.0


# --------------------------------------------------------------------------- dates

_MONTHS = (
    "january|february|march|april|june|july|august|september|october|november|december|"
    "jan|feb|mar|apr|may|jun|jul|aug|sept|sep|oct|nov|dec"
)
_DATE_TOKEN = re.compile(
    r"(\d{4}-\d{1,2}-\d{1,2}"
    r"|\d{1,2}[-/.]\d{1,2}[-/.]\d{2,4}"
    rf"|\d{{1,2}}[-/ .]?(?:{_MONTHS})[-/ .,]*\d{{2,4}}"
    rf"|(?:{_MONTHS})[ .-]?\d{{1,2}},?\s?\d{{4}})",
    re.I,
)
_DATE_FORMATS = (
    "%Y-%m-%d",
    "%d-%m-%Y", "%d/%m/%Y", "%d-%m-%y", "%d/%m/%y",
    "%d %b %Y", "%d-%b-%Y", "%d/%b/%Y", "%d%b%Y",
    "%d %b %y", "%d-%b-%y", "%d/%b/%y", "%d%b%y",
    "%d %B %Y", "%d-%B-%Y", "%d %B %y", "%d-%B-%y",
    "%b %d %Y", "%B %d %Y",
)


def parse_date(value: Any) -> date | None:
    """Parse the dates Indian banks print (always day-first) into a date."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if value == value and 20000 < float(value) < 80000:  # Excel serial day number
            return (datetime(1899, 12, 30) + timedelta(days=float(value))).date()
        return None
    s = norm_space(value)
    if not s:
        return None
    m = _DATE_TOKEN.search(s)
    if not m:
        return None
    token = re.sub(r"(?i)sept", "Sep", m.group(0))
    token = token.replace(",", " ").replace(".", "-")
    token = _WS.sub(" ", token).strip()
    for fmt in _DATE_FORMATS:
        try:
            d = datetime.strptime(token, fmt).date()
        except ValueError:
            continue
        if 1990 <= d.year <= 2100:
            return d
    return None


def fy_label(d: date, fy_start_month: int = 4) -> str:
    """Indian financial year label, e.g. 2026-11-15 -> 'FY2026-27'."""
    start_year = d.year if d.month >= fy_start_month else d.year - 1
    return f"FY{start_year}-{(start_year + 1) % 100:02d}"


def fmt_date(d: date | str | None, with_year: bool = True) -> str:
    if d is None or d == "":
        return "-"
    if isinstance(d, str):
        d = date.fromisoformat(d[:10])
    return f"{d.day} {d:%b %Y}" if with_year else f"{d.day} {d:%b}"


# --------------------------------------------------------------------------- formatting

_BANK_NAMES = {"KOTAK": "Kotak", "AXIS": "Axis", "YES": "Yes Bank"}  # the other banks go by their initials


def is_card(account: str) -> bool:
    """Is this a credit card, like 'HDFC-CARD-1111'?"""
    return "-CARD-" in account


def account_label(account: str) -> str:
    """'KOTAK-4321' -> 'Kotak ••4321', 'HDFC-CARD-1111' -> 'HDFC card ••1111'."""
    bank, _, last = account.partition("-")
    name = _BANK_NAMES.get(bank, bank)
    if is_card(account):
        name, last = f"{name} card", last.removeprefix("CARD-")
    return f"{name} ••{last}" if last.isdigit() else account


def group_indian(n: int) -> str:
    """12345678 -> '1,23,45,678' (lakh/crore grouping)."""
    s = str(abs(int(n)))
    if len(s) <= 3:
        return s
    head, tail = s[:-3], s[-3:]
    parts: list[str] = []
    while len(head) > 2:
        parts.insert(0, head[-2:])
        head = head[:-2]
    if head:
        parts.insert(0, head)
    return ",".join(parts + [tail])


def fmt_inr(x: Any, decimals: int = 0, symbol: str = RUPEE, signed: bool = False,
            minus: str = "-") -> str:
    """Format a rupee amount with Indian grouping: 123456.5 -> '₹1,23,457'."""
    if x is None or (isinstance(x, float) and x != x):
        return "-"
    quant = Decimal(1) if decimals == 0 else Decimal(1).scaleb(-decimals)
    q = Decimal(str(x)).quantize(quant, rounding=ROUND_HALF_UP)
    negative = q < 0
    q = abs(q)
    body = group_indian(int(q))
    if decimals:
        body += "." + f"{q:.{decimals}f}".split(".")[1]
    sign = minus if negative else ("+" if signed and q != 0 else "")
    return f"{sign}{symbol}{body}"


def fmt_compact(x: Any, symbol: str = RUPEE, minus: str = "-") -> str:
    """Short form for chart labels: 950 -> ₹950, 12500 -> ₹12.5K, 125000 -> ₹1.25L."""
    v = float(x)
    a = abs(v)
    if a >= 1e7:
        s = f"{a / 1e7:.2f}".rstrip("0").rstrip(".") + "Cr"
    elif a >= 1e5:
        s = f"{a / 1e5:.2f}".rstrip("0").rstrip(".") + "L"
    elif a >= 1e3:
        s = f"{a / 1e3:.1f}".rstrip("0").rstrip(".") + "K"
    else:
        s = f"{a:.0f}"
    return f"{minus if v < 0 and round(a) > 0 else ''}{symbol}{s}"


def pct(x: float | None, signed: bool = False) -> str:
    if x is None or x != x:
        return "-"
    return f"{x * 100:+.0f}%" if signed else f"{x * 100:.0f}%"


# --------------------------------------------------------------------------- files

def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def read_csv_str(path: Path) -> pd.DataFrame:
    """Read a CSV keeping every value as text (ref numbers must not become floats)."""
    return pd.read_csv(path, dtype=str, keep_default_na=False, encoding="utf-8-sig")


def write_csv_atomic(df: pd.DataFrame, path: Path, retries: int = 15) -> None:
    """Write via a temp file + rename so a crash never leaves a half-written CSV.

    Retries briefly because OneDrive sync or an open Excel window can hold a lock.
    Files are written UTF-8 with BOM so Excel shows ₹ and names correctly.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.stem}.", suffix=".tmp", dir=path.parent)
    os.close(fd)
    try:
        df.to_csv(tmp, index=False, encoding="utf-8-sig", lineterminator="\n")
        for attempt in range(retries):
            try:
                os.replace(tmp, path)
                return
            except PermissionError as exc:
                if attempt == retries - 1:
                    raise FileLockedError(
                        f"Could not write {path.name} - is it open in Excel? Close it and retry."
                    ) from exc
                time.sleep(0.2)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def now_iso() -> str:
    return datetime.now().replace(microsecond=0).isoformat(sep=" ")
