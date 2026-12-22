"""Find the transaction table inside a grid of cells and turn its rows into RawTxn.

Works on any tabular source (CSV rows, spreadsheet rows, PDF table cells) because
it locates the header row by column-name synonyms instead of fixed positions, so a
bank renaming "Withdrawal (Dr.)" to "Debit" does not break anything.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from ..util import norm_space, parse_amount, parse_date
from .model import RawTxn

_EXACT = {
    # dates
    "date": "date", "txn date": "date", "tran date": "date", "trans date": "date",
    "transaction date": "date", "posting date": "date", "post date": "date", "book date": "date",
    "value date": "value_date", "value dt": "value_date", "val date": "value_date", "value dat": "value_date",
    # description
    "narration": "narration", "description": "narration", "particulars": "narration",
    "details": "narration", "transaction details": "narration", "remarks": "narration",
    "transaction remarks": "narration", "transaction description": "narration",
    "transaction particulars": "narration",
    # reference
    "chq ref no": "ref", "chq ref number": "ref", "chq no": "ref", "cheque no": "ref",
    "cheque number": "ref", "ref no": "ref", "reference no": "ref", "reference number": "ref",
    "chq ref": "ref", "utr": "ref", "utr no": "ref", "cheque reference#": "ref", "chq no ref no": "ref",
    # amounts
    "withdrawal": "debit", "withdrawals": "debit", "withdrawal amt": "debit", "withdrawal amount": "debit",
    "debit": "debit", "debits": "debit", "debit amount": "debit", "debit amt": "debit", "dr": "debit",
    "withdrawal dr": "debit", "debit dr": "debit", "dr amount": "debit",
    "deposit": "credit", "deposits": "credit", "deposit amt": "credit", "deposit amount": "credit",
    "credit": "credit", "credits": "credit", "credit amount": "credit", "credit amt": "credit", "cr": "credit",
    "deposit cr": "credit", "credit cr": "credit", "cr amount": "credit",
    "amount": "amount", "txn amount": "amount", "transaction amount": "amount", "amt": "amount",
    "dr cr": "drcr_or_amount", "cr dr": "drcr_or_amount", "debit credit": "drcr_or_amount",
    "credit debit": "drcr_or_amount", "billingamountsign": "drcr_or_amount",
    "type": "type", "txn type": "type", "transaction type": "type",  # Dr/Cr, or in a card statement Domestic/International
    "balance": "balance", "closing balance": "balance", "available balance": "balance",
    "running balance": "balance", "bal": "balance", "balance amount": "balance", "balance amt": "balance",
    # serial
    "sl no": "serial", "s no": "serial", "sr no": "serial", "sno": "serial", "#": "serial", "no": "serial",
    "serial no": "serial", "srl no": "serial", "sl": "serial",
}

DR_FLAGS = {"DR", "D", "DEBIT", "WITHDRAWAL", "W"}
CR_FLAGS = {"CR", "C", "CREDIT", "DEPOSIT"}

_OPENING = re.compile(r"opening\s*bal|balance\s*b/?f|brought\s*forward|\bb/f\b", re.I)
_CLOSING = re.compile(r"closing\s*bal|balance\s*c/?f|carried\s*forward|\bc/f\b", re.I)
SUMMARY = re.compile(r"^\W*(account\s+)?statement\s+summary\b", re.I)  # ends the table: what follows are totals
_FOOTER = re.compile(
    r"page\s*\d+\s*(of|/)\s*\d+|statement\s+(generated|summary)|computer[- ]generated|"
    r"end of (the )?statement|this is a system|\*{3,}|^total\b|grand total",
    re.I,
)


def norm_header(cell: Any) -> str:
    s = norm_space(cell).lower().replace("₹", " ")
    s = re.sub(r"\(\s*(inr|rs\.?)\s*\)|\binr\b|\brs\b\.?", " ", s)
    s = re.sub(r"[^a-z0-9#]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def classify_header(cell: Any) -> str | None:
    h = norm_header(cell)
    if not h or len(h) > 40:
        return None
    if h in _EXACT:
        return _EXACT[h]
    words = set(h.split())
    if "date" in words:
        return "value_date" if "value" in words else "date"
    if words & {"narration", "description", "particulars", "remarks", "details"}:
        return "narration"
    if "balance" in words:
        return "balance"
    if ("dr" in words and "cr" in words) or ("debit" in words and "credit" in words):
        return "drcr_or_amount"
    if any(w.startswith("withdraw") for w in words) or "debit" in words:
        return "debit"
    if any(w.startswith("deposit") for w in words) or "credit" in words:
        return "credit"
    if words & {"amount", "amt"}:
        return None if "intl" in words else "amount"  # ICICI's cards: the amount in the foreign currency
    if words & {"chq", "cheque", "ref", "utr", "reference"} or "cheque" in h:
        return "ref"
    return None


def map_header(texts: list[str]) -> dict[str, int] | None:
    """Return {field: column index} if this row looks like the table header."""
    mapping: dict[str, int] = {}
    for i, t in enumerate(texts):
        f = classify_header(t)
        if f is None:
            continue
        if f == "drcr_or_amount" and mapping.get("balance") == i - 1:
            f = "balance_drcr"  # Kotak CSV: "... Balance, Dr / Cr"
        elif f == "date" and "date" in mapping:
            f = "value_date"
        mapping.setdefault(f, i)
    if "type" in mapping:
        mapping.setdefault("drcr_or_amount", mapping.pop("type"))
    has_amount = ("debit" in mapping and "credit" in mapping) or "amount" in mapping or "drcr_or_amount" in mapping
    if "date" in mapping and has_amount and ("narration" in mapping or "balance" in mapping):
        return mapping
    return None


def _width(texts: list[str]) -> int:
    """Number of cells, without the empty ones at the end."""
    return max((i + 1 for i, t in enumerate(texts) if t), default=0)


def _rejoin(cells: list[Any], surplus: int, at: int) -> list[Any]:
    """Put a narration back together that was split at its own commas."""
    return cells[:at] + [",".join(str(c) for c in cells[at:at + surplus + 1])] + cells[at + surplus + 1:]


def _get(cells: list[Any], mapping: dict[str, int], name: str) -> Any:
    i = mapping.get(name)
    if i is None or i >= len(cells):
        return None
    return cells[i]


def _text(cells: list[Any], mapping: dict[str, int], name: str) -> str:
    v = _get(cells, mapping, name)
    if isinstance(v, float) and v.is_integer():  # ref numbers read as floats from Excel
        v = int(v)
    return norm_space(v)


def _reference(ref: str) -> str:
    """HDFC fills a reference up with zeros to 16 digits, and prints only zeros when there is none."""
    return ref.lstrip("0") if re.fullmatch(r"0\d{9,}", ref) else ref


def _join_lines(txns: list[RawTxn], cuts_words: bool) -> None:
    """Put wrapped narrations back together. Most banks wrap them between two words. HDFC cuts them after a fixed
    number of characters, so there a line that is shorter than the others ended in a space."""
    lines = [[part.rstrip() for part in t.narration.split("\n") if part.strip()] for t in txns]
    lengths = Counter(len(part) for parts in lines for part in parts[:-1])
    full, n = lengths.most_common(1)[0] if lengths else (0, 0)
    if n * 2 < lengths.total():
        full = 0  # no fixed number: nothing to tell from a short line
    for t, parts in zip(txns, lines):
        text = ""
        for i, part in enumerate(parts):
            text += part if i == 0 or cuts_words and len(parts[i - 1]) >= full else " " + part
        t.narration = norm_space(text)


def _row_amount(cells: list[Any], m: dict[str, int]) -> tuple[int | None, bool]:
    """Signed paise for a row, and whether the sign had to be guessed."""
    if "debit" in m or "credit" in m:
        dr, _ = parse_amount(_get(cells, m, "debit"))
        cr, _ = parse_amount(_get(cells, m, "credit"))
        if dr is not None or cr is not None:
            return abs(cr or 0) - abs(dr or 0), False
    amount_col = "amount" if "amount" in m else ("drcr_or_amount" if "drcr_or_amount" in m else None)
    if amount_col is None:
        return None, False
    a, marker = parse_amount(_get(cells, m, amount_col))
    if a is None:
        return None, False
    flag = ""
    if amount_col == "amount" and "drcr_or_amount" in m:
        flag = _text(cells, m, "drcr_or_amount").upper().strip(".")
    if flag in DR_FLAGS or marker == "dr":
        return -abs(a), False
    if flag in CR_FLAGS or marker == "cr":
        return abs(a), False
    if a < 0:
        return a, False
    return a, True


def _row_balance(cells: list[Any], m: dict[str, int]) -> int | None:
    b, marker = parse_amount(_get(cells, m, "balance"))
    if b is None:
        return None
    flag = _text(cells, m, "balance_drcr").upper().strip(".")
    if flag in DR_FLAGS or marker == "dr":
        return -abs(b)  # overdrawn
    return b


def _last_number(texts: list[str]) -> int | None:
    for t in reversed(texts):
        v, _ = parse_amount(t)
        if v is not None:
            return v
    return None


@dataclass
class GridResult:
    txns: list[RawTxn] = field(default_factory=list)
    preamble: list[str] = field(default_factory=list)
    opening: int | None = None
    closing: int | None = None
    header: list[str] = field(default_factory=list)  # the column titles, normalised
    header_found: bool = False
    has_balance_col: bool = False
    skipped: int = 0
    continuations: int = 0


def _cell_text(c: Any) -> str:
    if isinstance(c, (datetime, date)):
        return c.isoformat()
    return norm_space(c)


def _read_summary(rows: list[list[str]]) -> dict[str, int]:
    """Opening and closing balance from the summary below the table. The amount is next to its title, or below it:

        Opening Balance | Debits   | Credits   | Closing Bal
        20,000.00       | 2,500.50 | 10,000.00 | 27,499.50
    """
    found: dict[str, int] = {}
    for row, below in zip(rows, [*rows[1:], []]):
        for i, title in enumerate(row):
            m = re.fullmatch(r"(opening|closing) bal(ance)?", norm_header(title))
            if m and m.group(1) not in found:
                cells = row[i + 1:i + 2] + (below[i:i + 1] if len(below) == len(row) else [])
                amount = next((a for a, _ in map(parse_amount, cells) if a is not None), None)
                if amount is not None:
                    found[m.group(1)] = amount
    return found


def extract(grid: list[list[Any]], cuts_words: bool = False, unquoted: bool = False) -> GridResult:
    """cuts_words: the bank cuts long narrations in the middle of a word.
    unquoted: a row with more cells than titles has commas in its narration (HDFC's text file doesn't quote them)."""
    res = GridResult()
    mapping: dict[str, int] | None = None
    width = 0
    summary: list[list[str]] | None = None  # the rows after the table, once it has ended
    for raw in grid:
        if not raw:
            continue
        cells = list(raw)
        texts = [_cell_text(c) for c in cells]
        if not any(texts):
            continue
        header = map_header(texts)
        if header is not None:
            mapping, width, summary = header, _width(texts), None
            res.header_found = True
            res.header = [norm_header(t) for t in texts[:width]]
            res.has_balance_col = res.has_balance_col or "balance" in header
            continue
        line = " ".join(t for t in texts if t)
        if mapping is None:
            res.preamble.append(line)
            continue
        if summary is None and SUMMARY.search(line):
            summary = []
        if summary is not None:
            summary.append([t for t in texts if t])
            continue
        surplus = _width(texts) - width
        if unquoted and surplus > 0 and "narration" in mapping:
            cells = _rejoin(cells, surplus, mapping["narration"])
            texts = [_cell_text(c) for c in cells]

        d = parse_date(_get(cells, mapping, "date"))
        narration = str(_get(cells, mapping, "narration") or "").strip("\n")  # its lines are joined at the end
        amount, ambiguous = _row_amount(cells, mapping)
        balance = _row_balance(cells, mapping)

        if d is None:
            if _OPENING.search(line):
                res.opening = balance if balance is not None else _last_number(texts)
            elif _CLOSING.search(line):
                res.closing = balance if balance is not None else _last_number(texts)
            elif _FOOTER.search(line):
                res.skipped += 1
            elif res.txns and amount is None and balance is None and narration.strip() and _only_text(texts, mapping):
                prev = res.txns[-1]
                prev.narration += "\n" + narration
                ref = _text(cells, mapping, "ref")
                if ref:
                    prev.ref_no = norm_space(prev.ref_no + ref)
                res.continuations += 1
            else:
                res.skipped += 1
            continue

        if amount is None or amount == 0:
            if _OPENING.search(line) and balance is not None:
                res.opening = balance
            elif _CLOSING.search(line) and balance is not None:
                res.closing = balance
            else:
                res.skipped += 1
            continue
        if _OPENING.search(narration) and not narration.strip().upper().startswith(("UPI", "IMPS", "NEFT")):
            res.skipped += 1  # an "Opening balance" pseudo-row that carries an amount
            continue

        res.txns.append(
            RawTxn(
                date=d,
                narration=narration,
                amount=amount,
                balance=balance,
                ref_no=_text(cells, mapping, "ref"),
                value_date=parse_date(_get(cells, mapping, "value_date")),
                ambiguous=ambiguous,
            )
        )
    totals = _read_summary(summary or [])
    res.opening, res.closing = totals.get("opening", res.opening), totals.get("closing", res.closing)
    _join_lines(res.txns, cuts_words)
    for t in res.txns:
        t.ref_no = _reference(t.ref_no)
    return res


def _only_text(texts: list[str], mapping: dict[str, int]) -> bool:
    """A wrapped-narration continuation line has content only in text columns."""
    allowed = {mapping.get(k) for k in ("narration", "ref", "serial", "value_date")}
    return all(not t for i, t in enumerate(texts) if i not in allowed)


# --------------------------------------------------------------------------- validation

def chain_breaks(txns: list[RawTxn], opening: int | None, closing: int | None = None) -> list[int]:
    """Rows where previous balance + amount != printed balance. Rows without a balance are checked together with the
    next one that has it. At the end of the statement, only its closing balance can confirm them."""
    breaks: list[int] = []
    prev = opening
    for i, t in enumerate(txns):
        if t.balance is None:
            prev = None if prev is None else prev + t.amount
            continue
        if prev is not None and prev + t.amount != t.balance:
            breaks.append(i)
        prev = t.balance
    if txns and txns[-1].balance is None and (closing is None or prev != closing):
        breaks.append(len(txns) - 1)
    return breaks


def finalize(txns: list[RawTxn], opening: int | None, closing: int | None = None
             ) -> tuple[list[RawTxn], list[int], list[str]]:
    """Put rows in chronological order, resolve unsigned amounts, verify the balance chain."""
    warnings: list[str] = []
    txns = list(txns)
    if len(txns) >= 2:
        if txns[0].date > txns[-1].date:
            txns.reverse()  # statement printed newest-first
        elif txns[0].date == txns[-1].date:
            if len(chain_breaks(txns[::-1], None)) < len(chain_breaks(txns, None)):
                txns.reverse()

    prev = opening
    unresolved = 0
    for t in txns:
        if t.ambiguous:
            if t.balance is not None and prev is not None and abs(t.balance - prev) == abs(t.amount):
                t.amount = t.balance - prev
                t.ambiguous = False
            else:
                t.amount = -abs(t.amount)
                unresolved += 1
        prev = t.balance if t.balance is not None or prev is None else prev + t.amount
    if unresolved:
        warnings.append(f"{unresolved} amount(s) had no Dr/Cr marker and were assumed to be debits.")

    if opening is None and txns and txns[0].balance is not None:
        opening = txns[0].balance - txns[0].amount
    return txns, chain_breaks(txns, opening, closing), warnings
