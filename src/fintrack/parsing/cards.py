"""Credit-card statements.

They print no balance after each transaction, so they are checked against their own totals instead: what you owed
before, minus your payments, plus your purchases, has to be what the statement says you owe now.

Signs are the same as in a bank account: a purchase is negative, and so is what you owe.
"""

from __future__ import annotations

import re
from calendar import monthrange
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from ..util import fmt_inr, norm_space, parse_amount, parse_date
from .grid import CR_FLAGS, DR_FLAGS, map_header, norm_header
from .model import RawTxn

# a card number with at least four hidden digits: 4000 00XX XXXX 1111, 400000******1111, 4000XXXXXXXX1111
_NUMBER = re.compile(r"(?<![\dXx*])(?:[\dXx*]{4}[ -]?){3}[\dXx*]{4}(?![\dXx*])")

# an amount with what banks print around it: ₹ is a "C" in the font of HDFC's PDFs and a "`" in that of ICICI and SBI
_MONEY = re.compile(r"(?P<sign>[+-]?)\s*(?:C|`|₹|Rs\.?|INR)?\s*(?P<number>\(?-?[\d,]*\d(?:\.\d{1,2})?\)?)\s*(?P<mark>CR|DR|C|D)?\.?", re.I)

_TOTAL = re.compile(r"(sub[ -]?|grand )?total\b", re.I)  # only without a date: TotalEnergies is a petrol station

# what the labels of the summary mean, once they are in small letters and without signs
_LABELS = {
    "before": re.compile(r"(opening|previous) bal(ance)?|(previous|last) statement (dues?|balance)"),
    "due": re.compile(r"total (amount |payment )?dues?|total outstanding|closing balance"),
    "paid": re.compile(r"payments?( credits?)?( received)?|credits?"),
    "spent": re.compile(r"purchases?( (debits?|charges))?|debits?|cash advances?|other debits? charges|(finance|interest) charges"),
    "dated": re.compile(r"statement (generation )?date"),
}
_VALUE = re.compile(r"[-+]?\s*(?:C|`|₹|Rs\.?)?\s*-?[\d,]+\.\d{2}\s*(?:CR|DR|C|D)?\.?", re.I)  # points have no decimals


@dataclass
class Cell:
    """A piece of text and where it stands on its line: points in a PDF, columns in a table."""

    text: str
    x0: float
    x1: float

    def far(self, other: "Cell") -> float:
        return abs(self.x0 + self.x1 - other.x0 - other.x1)


@dataclass
class Table:
    txns: list[RawTxn] = field(default_factory=list)
    rest: list[list[Cell]] = field(default_factory=list)  # the lines around the transactions
    header: list[str] = field(default_factory=list)

    @property
    def text(self) -> str:
        return "\n".join(" ".join(c.text for c in line) for line in self.rest)


def last_digits(text: str) -> str | None:
    """The last four digits of the first card number in the text."""
    for m in _NUMBER.finditer(text):
        number = re.sub(r"[ -]", "", m.group(0))
        if number[-4:].isdigit() and sum(ch in "Xx*" for ch in number) >= 4:
            return number[-4:]
    return None


def read_amount(cell: Any, mark: str = "") -> int | None:
    """Signed paise. An amount without a mark is a purchase; Cr, C, "+" or, in some exports, "-" make it a credit."""
    sign = ""
    if isinstance(cell, str):
        m = _MONEY.fullmatch(norm_space(cell))
        if m is None:
            return None
        cell, sign, mark = m["number"], m["sign"], m["mark"] or mark
    paise, _ = parse_amount(cell)
    if paise is None:
        return None
    mark = mark.upper().strip(". ")
    credit = mark in CR_FLAGS or mark not in DR_FLAGS and (sign != "" or paise < 0)
    return abs(paise) if credit else -abs(paise)


def _row_amount(cells: list[Any], columns: dict[str, int]) -> int | None:
    def cell(name: str) -> Any:
        i = columns.get(name)
        return cells[i] if i is not None and i < len(cells) else None

    if "amount" in columns:
        return read_amount(cell("amount"), norm_space(cell("drcr_or_amount")))
    if "debit" in columns or "credit" in columns:
        spent, paid = read_amount(cell("debit")), read_amount(cell("credit"))
        return None if spent is None and paid is None else abs(paid or 0) - abs(spent or 0)
    return read_amount(cell("drcr_or_amount"))


def extract(grid: list[list[Any]]) -> Table:
    table = Table()
    columns: dict[str, int] | None = None
    follows = False  # the row above is a transaction
    for cells in grid:
        texts = [norm_space(c) for c in cells]
        line = [Cell(t, i, i) for i, t in enumerate(texts) if t]
        header = map_header(texts)
        if header is not None:
            columns, table.header, follows = header, [norm_header(t) for t in texts], False
            continue
        amount = _row_amount(cells, columns) if columns else None
        text = texts[columns["narration"]] if columns and columns.get("narration", len(texts)) < len(texts) else ""
        day = None
        if amount and re.search(r"[A-Za-z]", text) and not any(_LABELS[k].fullmatch(norm_header(text)) for k in ("before", "due")):
            day = parse_date(cells[columns["date"]])
            if day is None and follows and not texts[columns["date"]] and not _TOTAL.match(text):
                day = table.txns[-1].date  # the tax on a fee has no date of its own
        if day is not None:
            table.txns.append(RawTxn(day, text, amount, None))
        elif line:
            table.rest.append(line)
        follows = day is not None
    table.txns.sort(key=lambda t: t.date)  # HDFC lists purchases abroad after the others
    return table


# --------------------------------------------------------------------------- the summary

def _split(text: str) -> tuple[str, str]:
    """'Previous Balance: ` 9,000.00 Dr' -> its label and its value."""
    m = re.search(r"[\s:]*(?:(?<![A-Za-z])(?:C|Rs\.?)\s?)?[-+`₹]?\s*\d", text)
    return (text[:m.start()], text[m.start():].strip(" :")) if m else (text, "")


def read_labels(lines: list[list[Cell]]) -> dict[str, list[str]]:
    """What the summary says: {"before": ["9,751.37"], ...}. A value is in the same cell as its label, in the next one,
    or below it."""
    found: dict[str, list[str]] = {name: [] for name in _LABELS}
    for n, line in enumerate(lines):
        for i, cell in enumerate(line):
            label, value = _split(cell.text)
            name = next((k for k, rx in _LABELS.items() if rx.fullmatch(norm_header(label))), None)
            if name is None:
                continue
            fits = parse_date if name == "dated" else _VALUE.fullmatch
            after = line[i + 1].text if i + 1 < len(line) else ""
            value = next((v for v in (value, after) if fits(v)), None) or _below(lines[n + 1:n + 4], line, cell, fits)
            if value:
                found[name].append(value)
    return found


def _below(lines: list[list[Cell]], titles: list[Cell], title: Cell, fits) -> str:
    """The value under a title, unless it stands under another title of the same line."""
    for line in lines:
        values = [c for c in line if fits(c.text)]
        if values:
            value = min(values, key=title.far)
            return value.text if min(titles, key=value.far) is title else ""
    return ""


@dataclass
class Check:
    ok: bool | None = None  # None: the statement has no totals to check against
    before: int | None = None
    due: int | None = None
    problem: str = ""


def check(txns: list[RawTxn], labels: dict[str, list[str]]) -> Check:
    """Do the transactions lead from what was owed before to what is owed now?"""
    def amounts(name: str) -> list[int]:
        return [a for a in map(read_amount, labels[name]) if a is not None]

    moved = sum(t.amount for t in txns)
    pairs = [(abs(b + moved - d), b, d) for b in amounts("before") for d in amounts("due")]
    if not pairs:
        return Check()
    off, before, due = min(pairs, key=lambda p: p[0])
    owed = before + moved
    result = Check(True, before, owed)
    if off and (off > 50 or due % 100):  # HDFC rounds what is due to whole rupees
        result = Check(False, before, due, f"with {_inr(before)} due before, its payments and purchases lead to {_inr(owed)}, "
                                           f"but it says {_inr(due)}")
    # its sums of payments and of purchases are exact, if they were read right: then they lead to what is due as well
    paid, spent = (sum(map(abs, amounts(name))) for name in ("paid", "spent"))
    if result.ok and paid + spent and abs(before + paid - spent - due) <= 50:
        got = sum(t.amount for t in txns if t.amount > 0)
        if (got, got - moved) != (paid, spent):
            result = Check(False, before, due, f"its payments make {_inr(got)} and its purchases {_inr(got - moved)}, "
                                               f"but it says {_inr(paid)} and {_inr(spent)}")
    return result


def _inr(paise: int) -> str:
    return fmt_inr(abs(paise) / 100, decimals=2)


def month_before(day: date) -> date:
    """The first day of the statement that ends on this day: the day after the last one, a month ago."""
    year, month = (day.year, day.month - 1) if day.month > 1 else (day.year - 1, 12)
    return date(year, month, min(day.day, monthrange(year, month)[1])) + timedelta(days=1)
