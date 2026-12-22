from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from pathlib import Path


class StatementError(Exception):
    """A statement could not be read."""


class PasswordRequired(StatementError):
    pass


class UnsupportedFile(StatementError):
    pass


class NoTransactionsFound(StatementError):
    pass


@dataclass
class RawTxn:
    date: date
    narration: str
    amount: int  # signed paise: + money in, - money out
    balance: int | None  # paise, account balance after this transaction
    ref_no: str = ""
    value_date: date | None = None
    ambiguous: bool = False  # the statement did not say whether this was Dr or Cr


@dataclass
class ParsedStatement:
    path: Path
    sha256: str
    file_type: str
    method: str  # which extraction strategy produced the transactions
    bank: str
    account: str
    account_known: bool  # the statement (or the settings) said which account it is
    period_start: date | None
    period_end: date | None
    opening_balance: int | None
    closing_balance: int | None
    txns: list[RawTxn]
    chain_breaks: list[int]  # indexes where prev_balance + amount != balance
    has_balance: bool
    warnings: list[str] = field(default_factory=list)

    @property
    def verified(self) -> bool:
        """Every row reconciles with the running balance (the strongest correctness check)."""
        return bool(self.txns) and self.has_balance and not self.chain_breaks

    @property
    def total_in(self) -> int:
        return sum(t.amount for t in self.txns if t.amount > 0)

    @property
    def total_out(self) -> int:
        return -sum(t.amount for t in self.txns if t.amount < 0)
