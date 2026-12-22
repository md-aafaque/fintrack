"""Synthetic credit-card statements of four banks, in the layouts that they offer for download.

Everything here is invented, and every file says so. All files hold the same month of the same card, so one list of
transactions is the truth for each of them. The layouts follow public descriptions, because no real statement may be used:
  https://github.com/jasim/dbu6/blob/main/custom-built-parsers/hdfc-cc-csv/fingerprint.md   (HDFC, CSV)
  https://github.com/jasim/dbu6/blob/main/custom-built-parsers/hdfc-cc-xls/fingerprint.md   (HDFC, Excel)
  https://github.com/ananthakumaran/paisa/tree/master/fixture/import   (ICICI, CSV)
  https://github.com/iamdebasis/Plutus-Offline-Expense-Tracker/blob/main/backend/tests/fake_cards.py   (PDFs)
  https://github.com/pratikPsh/burnrate/blob/main/docs/plans/pdf-parsing.md   (PDFs)
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

from hdfc import _Sheet, money

from fintrack.demo import BANNER
from fintrack.util import group_indian

LAST4 = "1111"  # the card whose bills are paid from the account in hdfc.py


@dataclass
class CardTxn:
    date: date
    text: str
    amount: int  # signed paise: a purchase is negative
    abroad: bool = False


TRUTH = [
    CardTxn(date(2026, 9, 13), "SWIGGY BENGALURU", -450_00),
    CardTxn(date(2026, 9, 14), "PYU*BIGBASKET BENGALURU", -1_234_50),
    CardTxn(date(2026, 9, 15), "NETBANKING TRANSFER", 1_500_00),
    CardTxn(date(2026, 9, 18), "CHAI POINT BENGALURU", -60_00),
    CardTxn(date(2026, 9, 18), "CHAI POINT BENGALURU", -60_00),  # two cups, two rows
    CardTxn(date(2026, 9, 20), "FCY MARKUP FEE", -45_30),
    CardTxn(date(2026, 9, 20), "IGST DB @ 18.00%", -8_15),
    CardTxn(date(2026, 9, 25), "SWIGGY BENGALURU", 200_00),  # a refund: only the mark says so
    CardTxn(date(2026, 9, 28), "AGODA COMPANY HOTEL BOOKING REF 5551234 MUMBAI", -8_999_00),  # too long for one line
    CardTxn(date(2026, 10, 1), "OPENAI CHATGPT SUBSCR USD 20.00", -1_771_32, abroad=True),
    CardTxn(date(2026, 10, 5), "CASHBACK CREDIT", 50_00),
    CardTxn(date(2026, 10, 10), "AUTOPAY THANK YOU", 8_250_75),
    CardTxn(date(2026, 10, 12), "INDIAN OIL PUNE", -2_000_00),
]


@dataclass
class Month:
    txns: list[CardTxn]
    opening: int  # what is owed is negative, like an overdrawn account
    end: date = date(2026, 10, 12)

    @property
    def start(self) -> date:
        return (self.end - timedelta(days=self.end.day)).replace(day=self.end.day) + timedelta(days=1)

    @property
    def pay_by(self) -> date:
        return self.end + timedelta(days=20)

    @property
    def paid(self) -> int:
        return sum(t.amount for t in self.txns if t.amount > 0)

    @property
    def spent(self) -> int:
        return -sum(t.amount for t in self.txns if t.amount < 0)

    @property
    def closing(self) -> int:
        return self.opening + self.paid - self.spent


MONTH = Month(TRUTH, -9_751_37)


def inr(paise: int) -> str:
    return f"{group_indian(abs(paise) // 100)}.{abs(paise) % 100:02d}"


def rupees(paise: int) -> int:
    """HDFC rounds the total due to whole rupees."""
    return (abs(paise) + 50) // 100 * 100


def write_hdfc_csv(path: Path, m: Month, rows: list[CardTxn]) -> None:
    """Billed statement, CSV. The fields are divided by ~|~, and purchases abroad come last."""
    zero = "0.00"
    lines = [["Name", f"ARJUN MEHTA ({BANNER})"], ["Address", "1 EXAMPLE STREET"], ["Address", "BENGALURU 560000"],
             ["Customer GSTN", " "], ["Payment Due Date", f"{m.pay_by:%d/%m/%Y}"], ["Statement Date", f"{m.end:%d/%m/%Y}"],
             ["Total Amount Due", inr(rupees(m.closing))], ["Minimum Amount Due", "720.00"], ["Credit Limit", "3,00,000.00"],
             ["Available Limit", "2,85,621.00"], ["Available Cash limit", "1,20,000.00"], [], ["Account Summary "],
             ["Opening Bal", "-", "Payment / Credit", "+", "Purchases / Debits", "+", "Finance Charges", "=", "Total Dues "],
             [inr(m.opening), "-", inr(m.paid), "+", inr(m.spent), "+", zero, "=", inr(rupees(m.closing))], [],
             [f"Card No: 4000 00XX XXXX {LAST4} "], [], ["AAN: 0000000000000000001 "], [], ["Past Dues (if any) "],
             ["Overlimit", "3 Months", "2 Months", "1 Month", " Current Dues", "Minimum Amount Due "],
             [zero, zero, zero, zero, "720.00", "720.00"], [], ["Domestic / International Transactions "],
             ["Transaction type", "Primary / Addon Customer Name", "DATE", "Description", "AMT", "Debit /Credit", "REWARDS", ""]]
    for i, t in enumerate(sorted(rows, key=lambda t: t.abroad)):
        lines.append(["International" if t.abroad else "Domestic", "ARJUN MEHTA", f"{t.date:%d/%m/%Y} 10:{i:02d}:07",
                      t.text.ljust(38), inr(t.amount), "Cr" if t.amount > 0 else "", "" if t.amount > 0 else "+ 2", ""])
    lines += [[], ["Reward Points Summary "],
              ["Opening Balance", "Feature + Bonus Reward Points Earned", "Disbursed", "Adjusted/Lapsed", "Closing Balance ",
               "Points expiring in next 30 days", "Points expiring in next 60 days"],
              ["1200", "34", "0", "0", "1234", "0", "0"], [],
              ["Registered Office Address: HDFC Bank Cards Division, Example Road, Chennai 600000"]]
    path.write_bytes("\r\n".join("~|~".join(line) for line in lines).encode("ascii"))


def write_hdfc_xls(path: Path, m: Month, rows: list[CardTxn]) -> None:
    """Billed statement, Excel: one sheet with 24 columns, most of them empty, and every amount a text."""
    import xlwt

    book = xlwt.Workbook()
    sheet = book.add_sheet("Statement")

    def row(n: int, **cells: str) -> None:
        for column, text in cells.items():
            sheet.write(n - 1, ord(column) - ord("A"), text)

    row(1, A=BANNER)
    row(3, A="ARJUN MEHTA", N=f"Credit Card No.: 400000XXXXXX{LAST4}")
    row(4, A="1 EXAMPLE STREET", N="Alternate Account Number: 0000000000000000001")
    row(6, A="Payment Due Date", E=f"{m.pay_by:%d %b, %Y}")
    row(7, A="Statement Date", E=f"{m.end:%d %b, %Y}")
    row(8, A="Total Amount Due", E=inr(rupees(m.closing)))
    row(9, A="Minimum Amount Due", E="720.00")
    row(14, A="Account Summary")
    row(15, A="Opening Bal", F="Payment / Credit", K="Purchases / Debits", P="Finance Charges", U="Total Dues")
    row(16, A=inr(m.opening), F=inr(m.paid), K=inr(m.spent), P="0.00", U=inr(rupees(m.closing)))
    row(18, A="Domestic / International Transactions")
    row(19, A="Transaction type", E="Primary / Addon Customer Name", J="Date & Time", M="Description", S="REWARDS", U="AMT",
        X="Debit / Credit")
    n = 20
    for i, t in enumerate(sorted(rows, key=lambda t: t.abroad)):
        row(n, A="International" if t.abroad else "Domestic", E="ARJUN MEHTA", J=f"{t.date:%d/%m/%Y} / 10:{i:02d}", M=t.text,
            S="" if t.amount > 0 else "+ 2", U=inr(t.amount), X="Cr" if t.amount > 0 else "")
        n += 1
    row(n + 1, A="Reward Points Summary")
    row(n + 2, A="Opening Balance", F="Earned", K="Disbursed", U="Closing Balance")
    row(n + 3, A="1200", F="34", K="0", U="1234")
    book.save(str(path))


def write_icici_csv(path: Path, m: Month, rows: list[CardTxn]) -> None:
    """Only the transactions: no totals, no date of the statement, and the bank's name nowhere."""
    lines = [["Accountno:", "0000000000000001"], ["Customer Name:", f"MR ARJUN MEHTA ({BANNER})"], ["Address:", "1 EXAMPLE STREET"],
             ["Transaction Details:"], ["Date", "Sr.No.", "Transaction Details", "Reward Point Header", "Intl.Amount",
                                        "Amount(in Rs)", "BillingAmountSign"], [f"4000XXXXXXXX{LAST4}"]]
    for i, t in enumerate(rows):
        lines.append([f"{t.date:%d/%m/%Y}", str(7260000000 + i), t.text, "0" if t.amount > 0 else "4", "20" if t.abroad else "0",
                      money(abs(t.amount)).replace(",", ""), "CR" if t.amount > 0 else ""])
    path.write_text("\n".join(",".join(f'"{cell}"' for cell in line) for line in lines) + "\n", encoding="utf-8")


def _summary(doc: _Sheet, xs: list[float], labels: list[str], values: list[str], bold: bool = False) -> None:
    for x, label in zip(xs, labels):
        doc.text(x, label, size=6.5)
        if bold:  # some banks draw a title twice, a hair apart
            doc.text(x + 0.3, label, size=6.5)
    doc.y += 12
    for x, value in zip(xs, values):
        doc.text(x, value)
    doc.y += 24


def write_hdfc_pdf(path: Path, m: Month, rows: list[CardTxn]) -> None:
    """The older PDF: a table for purchases in India, one for those abroad, "Cr" after a credit."""
    doc = _Sheet(path, (596, 842))
    doc.text(40, "HDFC Bank Credit Card Statement", y=40, size=12)
    doc.text(40, BANNER, y=52, size=6)
    doc.text(40, f"Card No: 4000 00XX XXXX {LAST4}", y=70)
    doc.text(320, f"Statement Date:{m.end:%d/%m/%Y}", y=70)
    doc.text(40, f"Payment Due Date {m.pay_by:%d/%m/%Y}", y=82)
    doc.text(320, "Credit Limit 3,00,000", y=82)
    doc.y = 104
    _summary(doc, [40, 140, 250, 360, 470], ["Opening Balance", "Payment/Credits", "Purchase/Debits", "Finance Charges", "Total Dues"],
             [inr(m.opening), inr(m.paid), inr(m.spent), "0.00", inr(rupees(m.closing))])
    for abroad, title in [(False, "Domestic Transactions"), (True, "International Transactions")]:
        doc.text(40, title, size=9)
        doc.y += 14
        doc.text(40, "Date")
        doc.text(120, "Transaction Description")
        doc.text(550, "Amount (in Rs.)", "right")
        doc.y += 14
        for t in rows:
            if t.abroad == abroad:
                lines = _wrap(t.text, 30)
                doc.text(40, f"{t.date:%d/%m/%Y}")
                doc.text(536, inr(t.amount), "right")
                if t.amount > 0:
                    doc.text(539, "Cr")
                for line in lines:
                    doc.text(120, line)
                    doc.y += 11
                doc.y += 4
        doc.y += 10
    doc.text(40, "Reward Points Summary", size=9)
    doc.y += 14
    _summary(doc, [40, 160, 260, 360], ["Opening Balance", "Earned", "Redeemed", "Closing Balance"], ["1,200", "34", "0", "1,234"])
    doc.c.save()


def _wrap(text: str, width: int) -> list[str]:
    """Between two words, unlike in HDFC's account statements."""
    lines = [""]
    for word in text.split():
        if len(lines[-1]) + len(word) + 1 > width:
            lines.append("")
        lines[-1] = f"{lines[-1]} {word}".strip()
    return lines


def write_hdfc_pdf_new(path: Path, m: Month, rows: list[CardTxn]) -> None:
    """The newer PDF: the time next to the date, "+" before a credit, ₹ in a font that reads as "C", a dot that reads as
    "l", and long descriptions centred on their row. Two pages, both with the column titles."""
    doc = _Sheet(path, (596, 842))

    def titles() -> None:
        for x, title, align in [(40, "DATE & TIME", "left"), (150, "TRANSACTION DESCRIPTION", "left"), (400, "REWARDS", "left"),
                                (530, "AMOUNT", "right"), (550, "PI", "left")]:
            doc.text(x, title, align)
        doc.y += 18

    doc.text(40, "HDFC Bank Credit Cards", y=40, size=12)
    doc.text(40, BANNER, y=52, size=6)
    doc.text(40, f"Credit Card No. 400000XXXXXX{LAST4}", y=70)
    doc.text(300, f"Billing Period {m.start:%d %b, %Y} - {m.end:%d %b, %Y}", y=70)
    doc.y = 92
    _summary(doc, [40, 330], ["TOTAL AMOUNT DUE", "MINIMUM DUE"], [f"C{inr(rupees(m.closing))}", "C720.00"])
    _summary(doc, [40, 170, 300, 430], ["PREVIOUS STATEMENT DUES", "PAYMENTS/CREDITS RECEIVED", "PURCHASES/DEBIT", "FINANCE CHARGES"],
             [f"C{inr(m.opening)}", f"C{inr(m.paid)}", f"C{inr(m.spent)}", "C0.00"])
    doc.text(40, "Domestic Transactions", size=9)
    doc.y += 16
    titles()
    for i, t in enumerate(sorted(rows, key=lambda t: t.abroad)):
        if i == 7:
            doc.text(280, "Page 1 of 2", y=800)
            doc.c.showPage()
            doc.text(40, "HDFC Bank Credit Cards", y=40, size=9)
            doc.y = 70
            titles()
        if t.abroad:
            doc.text(40, "International Transactions", size=9)
            doc.y += 16
            titles()
        lines = _wrap(t.text, 30)
        for n, line in enumerate(lines):
            doc.text(150, line, y=doc.y + 9 * (n - (len(lines) - 1) / 2))
        doc.text(40, f"{t.date:%d/%m/%Y}| 10:{i:02d}")
        if t.amount < 0:
            doc.text(405, "+ 2")
        doc.text(530, f"{'+ ' if t.amount > 0 else ''}C {inr(t.amount)}", "right")
        doc.text(552, "l")
        doc.y += 22
    doc.text(280, "Page 2 of 2", y=800)
    doc.c.save()


def write_icici_pdf(path: Path, m: Month, rows: list[CardTxn]) -> None:
    """Titles in bold above their figures, ₹ as a backtick, a serial number after the date, and CR after a credit."""
    doc = _Sheet(path, (596, 842))
    doc.text(40, "ICICI Bank Credit Card Statement", y=40, size=12)
    doc.text(40, BANNER, y=52, size=6)
    doc.text(40, f"Card Number 4000 XXXX XXXX {LAST4}", y=68)
    doc.y = 84
    _summary(doc, [40, 220], ["STATEMENT DATE", "PAYMENT DUE DATE"], [f"{m.end:%B %d, %Y}", f"{m.pay_by:%B %d, %Y}"], bold=True)
    _summary(doc, [40, 135, 230, 325, 420, 505], ["Previous Balance", "Purchases / Charges", "Cash Advances", "Payments / Credits",
                                                  "Total Amount due", "Minimum Amount due"],
             [f"` {inr(m.opening)}", f"` {inr(m.spent)}", "` 0.00", f"` {inr(m.paid)}", f"` {inr(m.closing)}", "` 720.00"], bold=True)
    for x, title in [(40, "Date"), (100, "SerNo."), (170, "Transaction Details"), (370, "Reward Points"), (440, "Intl.# amount"),
                     (510, "Amount (in `)")]:
        doc.text(x, title)
    doc.y += 14
    for i, t in enumerate(rows):
        doc.text(40, f"{t.date:%d/%m/%Y}")
        doc.text(100, str(8800000000 + i))
        doc.text(380, "0" if t.amount > 0 else "4")
        if t.abroad:
            doc.text(446, "20.00 USD")
        doc.text(556, inr(t.amount), "right")
        if t.amount > 0:
            doc.text(559, "CR")
        for line in _wrap(t.text, 40):
            doc.text(170, line)
            doc.y += 10
        doc.y += 4
    doc.c.save()


def write_axis_pdf(path: Path, m: Month, rows: list[CardTxn]) -> None:
    """Dr or Cr after every amount, the kind of shop in a column of its own, and text under the table that names the
    card again."""
    doc = _Sheet(path, (596, 842))
    doc.text(40, "Axis Bank", y=40, size=12)
    doc.text(40, f"Credit Card Statement   {BANNER}", y=52, size=6)
    doc.text(40, f"Card No: 400000******{LAST4}", y=68)
    doc.text(300, f"Statement Period: {m.start:%d/%m/%Y} To {m.end:%d/%m/%Y}", y=68)
    doc.text(40, f"Statement Generation Date: {m.end:%d/%m/%Y}", y=80)
    doc.text(300, f"Payment Due Date: {m.pay_by:%d/%m/%Y}", y=80)
    doc.y = 100
    payments = sum(t.amount for t in m.txns if t.amount > 1_000_00)
    fees = -sum(t.amount for t in m.txns if "FEE" in t.text or "IGST" in t.text)
    _summary(doc, [40, 120, 180, 235, 295, 370, 480], ["Previous Balance", "Payments", "Credits", "Purchase", "Cash Advance",
                                                       "Other Debit & Charges", "Total Payment Due"],
             [f"{inr(m.opening)} Dr", inr(payments), inr(m.paid - payments), inr(m.spent - fees), "0.00", inr(fees), f"{inr(m.closing)} Dr"])
    for x, title in [(40, "DATE"), (110, "TRANSACTION DETAILS"), (330, "MERCHANT CATEGORY"), (480, "AMOUNT (Rs.)")]:
        doc.text(x, title)
    doc.y += 14
    for t in rows:
        doc.text(40, f"{t.date:%d/%m/%Y}")
        doc.text(330, "RESTAURANTS" if "CHAI" in t.text else "")
        doc.text(480, f"{inr(t.amount)} {'Cr' if t.amount > 0 else 'Dr'}")
        for line in _wrap(t.text, 34):
            doc.text(110, line)
            doc.y += 10
        doc.y += 4
    doc.y += 10
    doc.text(220, "**** End of Statement ****")
    doc.y += 24
    doc.text(40, f"Your cheque should be payable to Axis Bank Card No.400000******{LAST4} .")
    doc.y += 12
    doc.text(40, "Some terms change from 15-12-2026. Interest on 1,000.00 for a month: 36.00")
    doc.c.save()


def write_sbi_pdf(path: Path, m: Month, rows: list[CardTxn]) -> None:
    """Dates like "13 Sep 26", D or C after every amount, and the tax on a fee without a date of its own."""
    doc = _Sheet(path, (596, 842))
    doc.text(40, "SBI Card", y=40, size=12)
    doc.text(40, BANNER, y=52, size=6)
    doc.y = 70
    _summary(doc, [40, 200, 330], ["Credit Card Number", "Statement Date", "Payment Due Date"],
             [f"XXXX XXXX XXXX {LAST4}", f"{m.end:%d %b %Y}", f"{m.pay_by:%d %b %Y}"])
    _summary(doc, [40, 150, 250, 350, 460], ["Previous Balance ( ` )", "Credits ( ` )", "Debits ( ` )", "Interest Charges ( ` )",
                                             "Total Outstanding ( ` )"],
             [inr(m.opening), inr(m.paid), inr(m.spent), "0.00", inr(m.closing)])
    for x, title in [(40, "Date"), (120, "Transaction Details"), (480, "Amount ( ` )")]:
        doc.text(x, title)
    doc.y += 14
    for t in rows:
        if not t.text.startswith("IGST"):
            doc.text(40, f"{t.date:%d %b %y}")
        doc.text(530, inr(t.amount), "right")
        doc.text(536, "C" if t.amount > 0 else "D")
        for line in _wrap(t.text, 40):
            doc.text(120, line)
            doc.y += 10
        doc.y += 4
    doc.c.save()


WRITERS = {"hdfc.csv": write_hdfc_csv, "hdfc.xls": write_hdfc_xls, "hdfc.pdf": write_hdfc_pdf, "hdfc-new.pdf": write_hdfc_pdf_new,
           "icici.csv": write_icici_csv, "icici.pdf": write_icici_pdf, "axis.pdf": write_axis_pdf, "sbi.pdf": write_sbi_pdf}


def write(path: Path, month: Month = MONTH, rows: list[CardTxn] | None = None, layout: str = "") -> Path:
    """rows: what the table shows, if that isn't what the totals were made from (a misread or missing row)."""
    WRITERS[layout or path.name](path, month, month.txns if rows is None else rows)
    return path
