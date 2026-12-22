"""Statement parsing: any supported file -> verified list of transactions.

Deliberately deterministic (no LLM): every amount is read from the file and every row
is checked against the running balance printed by the bank, so a misread digit cannot
slip into your data unnoticed.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

from ..util import _DATE_TOKEN, parse_amount, parse_date, sha256_file
from . import grid as gridmod
from .model import (
    NoTransactionsFound,
    ParsedStatement,
    PasswordRequired,
    RawTxn,
    StatementError,
    UnsupportedFile,
)
from .readers import read_tabular, sniff

__all__ = [
    "parse_statement", "ParsedStatement", "RawTxn", "StatementError", "PasswordRequired",
    "UnsupportedFile", "NoTransactionsFound", "SUPPORTED_SUFFIXES",
]

SUPPORTED_SUFFIXES = {".pdf", ".csv", ".xls", ".xlsx", ".txt", ".htm", ".html"}

_ACCOUNT = re.compile(r"(?:a/?c|account)\s*(?:no\.?|number|num|#)?\s*[:\-]?\s*([0-9Xx*]{6,20})", re.I)
_DATE = "(?:" + _DATE_TOKEN.pattern[1:]  # same pattern, non-capturing
_PERIOD = re.compile(rf"(?:period|from|between)\s*:?\s*({_DATE})\s*(?:to|till|until|-|–)\s*:?\s*({_DATE})", re.I)
_OPENING = re.compile(r"opening\s+balance[^0-9\-]{0,30}(-?[\d,]+\.\d{1,2})", re.I)
_CLOSING = re.compile(r"closing\s+balance[^0-9\-]{0,30}(-?[\d,]+\.\d{1,2})", re.I)
_BANKS = [("KOTAK", r"kotak"), ("HDFC", r"hdfc\s+bank"), ("ICICI", r"icici\s+bank"), ("SBI", r"state bank of india"),
          ("AXIS", r"axis\s+bank"), ("IDFC", r"idfc\s+first"), ("YES", r"yes\s+bank")]
_IFSC = re.compile(r"IFSC(?:\s*code)?[^A-Z0-9]{0,20}([A-Z]{4})0[A-Z0-9]{6}\b", re.I)
_IFSC_BANKS = {"KKBK": "KOTAK", "HDFC": "HDFC", "ICIC": "ICICI", "SBIN": "SBI", "UTIB": "AXIS", "IDFB": "IDFC", "YESB": "YES"}
_CUTS_WORDS = {"HDFC"}  # banks that cut a long narration at a fixed length, in the middle of a word if need be


@dataclass
class _Meta:
    bank: str | None = None
    last4: str | None = None
    period_start: object = None
    period_end: object = None
    opening: int | None = None
    closing: int | None = None


def find_bank(text: str) -> str | None:
    """From the branch's IFSC code, or else the bank that is named first."""
    m = _IFSC.search(text)
    if m and m.group(1).upper() in _IFSC_BANKS:
        return _IFSC_BANKS[m.group(1).upper()]
    named = [(m.start(), code) for code, rx in _BANKS if (m := re.search(rx, text, re.I))]
    return min(named)[1] if named else None


def _extract_meta(text: str) -> _Meta:
    meta = _Meta(bank=find_bank(text))
    for m in _ACCOUNT.finditer(text):
        digits = re.sub(r"\D", "", m.group(1))
        if len(digits) >= 4:
            meta.last4 = digits[-4:]
            break
    m = _PERIOD.search(text)
    if m:
        meta.period_start, meta.period_end = parse_date(m.group(1)), parse_date(m.group(2))
    m = _OPENING.search(text)
    if m:
        meta.opening = parse_amount(m.group(1))[0]
    m = _CLOSING.search(text)
    if m:
        meta.closing = parse_amount(m.group(1))[0]
    return meta


@dataclass
class _Candidate:
    method: str
    result: gridmod.GridResult
    txns: list[RawTxn]
    breaks: list[int]
    warnings: list[str]

    @property
    def score(self) -> tuple:
        n = len(self.txns)
        return (n > 0, n > 0 and not self.breaks, n, -len(self.breaks), sum(bool(t.narration) for t in self.txns))


def _evaluate(method: str, grid, cuts_words: bool = False, unquoted: bool = False) -> _Candidate:
    res = gridmod.extract(grid, cuts_words, unquoted)
    txns, breaks, warnings = gridmod.finalize(res.txns, res.opening, res.closing)
    return _Candidate(method, res, txns, breaks if res.has_balance_col else [], warnings)


def parse_statement(path: str | os.PathLike, password: str | None = None,
                    default_bank: str = "KOTAK", default_account: str = "") -> ParsedStatement:
    path = Path(path)
    if not path.is_file():
        raise StatementError(f"{path}: file not found")
    file_type = sniff(path)
    texts: list[str] = []
    best: _Candidate | None = None

    if file_type == "pdf":
        from . import pdf as pdfmod

        password = password or os.environ.get("FIN_PDF_PASSWORD")
        pdf = pdfmod.open_pdf(path, password)
        try:
            texts.append(pdfmod.meta_text(pdf))
            pdf_bank = find_bank(texts[0]) or find_bank(pdfmod.signature(pdf))
            for method, grid in pdfmod.candidates(pdf):
                cand = _evaluate(method, grid, cuts_words=pdf_bank in _CUTS_WORDS)
                if best is None or cand.score > best.score:
                    best = cand
        finally:
            pdf.close()
    else:
        tables = read_tabular(path, file_type)
        cands = [_evaluate(method, grid) for method, grid in tables]
        cands += [_evaluate(method, grid, unquoted=True) for method, grid in tables if method == "csv"]
        for cand in cands:
            if best is None or cand.score > best.score:
                best = cand
        # small info tables (account number, period) that sit beside the transaction table
        texts.extend(line for c in cands if c is not best and not c.result.header_found for line in c.result.preamble)

    if best is None or not best.txns:
        raise NoTransactionsFound(
            f"{path.name}: no transaction table found. If this is a PDF, try downloading the "
            "statement as Excel or CSV from your bank's net banking instead."
        )

    texts.extend(best.result.preamble)
    meta = _extract_meta("\n".join(texts))
    if file_type == "pdf":
        meta.bank = meta.bank or pdf_bank
    elif "value dat" in best.result.header:
        meta.bank = meta.bank or "HDFC"  # its text file has only the table, but this title gives it away
    bank = meta.bank or default_bank
    other = default_account.upper().split("-")[0]
    if meta.bank and other != meta.bank and other in {code for code, _ in _BANKS}:
        default_account = ""  # it is at another bank
    if meta.last4:
        account = f"{bank}-{meta.last4}"
    else:
        account = default_account or f"{bank}-MAIN"

    txns = best.txns
    warnings = list(best.warnings)
    opening = meta.opening if meta.opening is not None else best.result.opening
    closing = meta.closing if meta.closing is not None else best.result.closing
    breaks = best.breaks
    has_balance = best.result.has_balance_col

    if has_balance:
        breaks = gridmod.chain_breaks(txns, opening, closing)
        if txns[-1].balance is None and len(txns) - 1 in breaks:
            warnings.append("The last row has no balance, so it can't be checked.")
    if has_balance and closing is not None and txns[-1].balance is not None and txns[-1].balance != closing:
        warnings.append("Last row's balance does not match the statement's closing balance - rows may be missing.")
        if len(txns) - 1 not in breaks:
            breaks = breaks + [len(txns) - 1]
    if not has_balance:
        warnings.append("No balance column: rows cannot be verified, and gaps between statements cannot be detected.")

    return ParsedStatement(
        path=path,
        sha256=sha256_file(path),
        file_type=file_type,
        method=best.method,
        bank=bank,
        account=account,
        account_known=bool(meta.last4 or default_account),
        period_start=meta.period_start or txns[0].date,
        period_end=meta.period_end or txns[-1].date,
        opening_balance=opening if opening is not None else (
            txns[0].balance - txns[0].amount if txns[0].balance is not None else None),
        closing_balance=closing if closing is not None else txns[-1].balance,
        txns=txns,
        chain_breaks=breaks,
        has_balance=has_balance,
        warnings=warnings,
    )
