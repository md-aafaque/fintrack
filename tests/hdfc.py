"""Synthetic HDFC Bank statements, in the layouts that NetBanking exports and the bank mails.

Everything here is invented, and every file says so. The layouts (column names, letterhead, rules, summary) follow
public descriptions of the format, because no real statement may be used:
  https://github.com/jasim/dbu6/blob/main/custom-built-parsers/hdfc-bank-xls/fingerprint.md   (Excel)
  https://github.com/ananthakumaran/paisa/tree/master/fixture/import/HDFC%20Account%20Statement   (delimited text)
  https://github.com/audemed44/ledger/blob/main/internal/fixture/layouts.go   (both PDFs)
"""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

from fintrack.demo import BANNER, DemoTxn

ACCOUNT_NO = "50100000004242"
CARD = "400000XXXXXX4242"  # the debit card
START, END = date(2026, 9, 1), date(2026, 10, 31)
OPENING = 45_000_00  # as a bare number, 45000 could also be an Excel date (15 Mar 2023)

# (day in September, narration, reference, signed paise): one of each kind that HDFC prints
KINDS = [
    (1, "NEFT CR-CITI0000002-ACME SOFTWARE PRIVATE LIMITED-ARJUN MEHTA-CITIN26244000001", "CITIN26244000001", 95_000_00),
    (2, "UPI-SWIGGY-SWIGGY8@YBL-YESB0MCHUPI-624512345601-FOOD ORDER", "0000624512345601", -456_00),
    (2, "50100000009999-TPT-RENT SEPTEMBER-MEENA IYER", "0000000612345602", -24_000_00),
    (3, f"POS {CARD} DECATHLON SPORTS POS DEBIT", "0000624612345603", -2_499_00),
    (4, f"ATW-{CARD}-S1ANBG01-BENGALURU", "0000000000001001", -3_000_00),
    (5, "IMPS-624812345604-ARJUN MEHTA-KKBK-XXXXXX4321-TO SAVINGS", "0000624812345604", -10_000_00),
    (5, "FEE-ATM CASH(1TXN)05/09/26-MIR2624800001", "MIR2624800001000", -24_78),
    (7, "NEFT DR-SBIN0000999-RAMESH TRADERS-NETBANK, MUM-HDFCN26250000001-INVOICE 12", "HDFCN26250000001", -4_150_50),
    (8, "ACH D- BSE LIMITED-P1234567", "0000001234567001", -5_000_00),
    (9, f"ME DC SI {CARD} NETFLIX", "0000625212345605", -649_00),
    (10, "CC 000400000XXXXXX1111 AUTOPAY SI-TAD", "0000000123456001", -8_250_75),
    (12, "UPI-MANJUNATHA S-9900000001@OKAXIS-UTIB0000001-625512345606-VEGETABLES", "0000625512345606", -240_00),
    (13, "REV-UPI-50100000004242-SWIGGY8@YBL-624512345601-FAILED", "0000625612345607", 456_00),
    (14, f"NWD-{CARD}-0E123456-MYSURU", "0000000000001002", -2_000_00),
    (15, "IB BILLPAY DR-HDFCWI-400000XXXXXX1111", "0000625812345608", -1_500_00),
    (16, "UPI-XXXXXX1568-BARB0VJKANA-625912345609-NA", "0000625912345609", -350_00),
    (18, ".IMPS P2A CHARGES 624812345604 INCL GST", "MIR2626100001000", -5_90),
    (19, "50100000009998-TPT-SHARE OF GIFTS-KAVITA RAO", "0000000612345611", -1_200_00),
    (21, "50100000008888- RD INSTALLMENT-SEP 2026", "0000000000000000", -2_000_00),
    (25, "UPI-BLINKIT-BLINKIT@HDFCBANK-HDFC0000001-626812345610-ORDER/88", "0000626812345610", -612_00),
    (30, "INTEREST PAID TILL 30-SEP-2026", "000000000000000", 312_00),
]


def transactions() -> list[DemoTxn]:
    """The kinds above in September and again in October, and small payments in between: enough for several pages."""
    out = [DemoTxn(date(2026, month, day), text, amount, ref) for month in (9, 10) for day, text, ref, amount in KINDS]
    for i in range((END - START).days):
        day, rrn = START + timedelta(days=i), 700000000000 + i
        out.append(DemoTxn(day, f"UPI-NANDINI MILK PARLOUR-NANDINI.MILK@OKHDFCBANK-HDFC0000002-{rrn}-MILK AND CURD",
                           -(30_00 + i * 25), f"{rrn:016d}"))
    out.sort(key=lambda t: t.date)
    balance = OPENING
    for t in out:
        balance += t.amount
        t.balance = balance
    return out


def money(paise: int) -> str:
    return f"{paise / 100:,.2f}"  # 1,234,567.00: HDFC's PDFs don't use the Indian grouping


def _totals(txns: list[DemoTxn]) -> dict:
    out = [-t.amount for t in txns if t.amount < 0]
    into = [t.amount for t in txns if t.amount > 0]
    return {"opening": txns[0].balance - txns[0].amount, "closing": txns[-1].balance, "debits": sum(out),
            "credits": sum(into), "dr": len(out), "cr": len(into)}


def write_xls(path: Path, txns: list[DemoTxn], start: date = START, end: date = END) -> None:
    """The Excel download: a letterhead of 19 rows, rules of asterisks around the table, a summary under it."""
    import xlwt

    s = _totals(txns)
    mask = ["*" * 8, "*" * 34, "*" * 12, "*" * 8, "*" * 18, "*" * 18, "*" * 18]
    rows: list[list] = [
        [f"HDFC BANK Ltd.            Page No .: 1            Statement of accounts            {BANNER}"], [], [],
        ["", "", "", "", "Account Branch :EXAMPLE BRANCH"], ["MR.     ARJUN MEHTA", "", "", "", "Address :EXAMPLE ROAD,"],
        ["1 EXAMPLE STREET", "", "", "", "City :BENGALURU 560000"], ["BENGALURU 560000", "", "", "", "State :KARNATAKA"],
        ["KARNATAKA INDIA", "", "", "", "Phone no. :18000000000/18000000001"], ["", "", "", "", "Email :arjun@example.com"],
        ["JOINT HOLDERS :", "", "", "", "OD Limit :0.00   Currency :INR"], ["", "", "", "", "Cust ID :10000001"],
        ["Nomination  :  Registered", "", "", "", f"Account No :{ACCOUNT_NO}   SAVINGS"],
        [f"Statement From  :  {start:%d/%m/%Y}         To  :  {end:%d/%m/%Y}", "", "", "", "A/C Open Date :12/06/2021"],
        ["", "", "", "", "Account Status :Regular"], ["", "", "", "", "RTGS/NEFT IFSC :HDFC0000001   MICR :560240002"],
        ["", "", "", "", "Branch Code :1   Account Type :SAVINGS A/C"], [], [], [], ["*" * 120],
        ["Date", "Narration", "Chq./Ref.No.", "Value Dt", "Withdrawal Amt.", "Deposit Amt.", "Closing Balance"], mask]
    for t in txns:
        rows.append([f"{t.date:%d/%m/%y}", t.narration, t.ref, f"{t.date:%d/%m/%y}", -t.amount / 100 if t.amount < 0 else "",
                     t.amount / 100 if t.amount > 0 else "", t.balance / 100])
    rows += [[], mask, ["*" * 90], [], ["STATEMENT SUMMARY  :-"],
             ["Opening Balance", "", "", "", "Debits", "Credits", "Closing Bal"],
             [s["opening"] / 100, "", "", "", s["debits"] / 100, s["credits"] / 100, s["closing"] / 100], [],
             ["", "", "", "", "Dr Count", "Cr Count"], ["", "", "", "", float(s["dr"]), float(s["cr"])], [], [],
             ["Generated On:", "01-Nov-2026 09:00:00", "", "Generated By:", "10000001", "Requesting Branch Code:", "NET"], [],
             ["State account branch GSTN:", "29AAAAA0000A1Z5"],
             ["This is a computer generated statement and does not require signature."], [], ["---  End Of Statement ---"]]
    book = xlwt.Workbook()
    sheet = book.add_sheet("Sheet 1")
    for r, row in enumerate(rows):
        for c, value in enumerate(row):
            if value != "":
                sheet.write(r, c, value)
    book.save(str(path))


def write_delimited(path: Path, txns: list[DemoTxn], start: date = START, end: date = END) -> None:
    """The "Delimited" download: only the table, padded with spaces. No bank, no account number, and no quotes around
    a narration that contains a comma."""
    head = ["  Date     ", "Narration".ljust(120), "Value Dat", "Debit Amount       ", "Credit Amount      ",
            "Chq/Ref Number   ", "Closing Balance"]
    lines = ["", ",".join(head)]
    for t in txns:
        day = f"{t.date:%d/%m/%y} "
        lines.append(",".join([f" {day} ", t.narration.ljust(120), day, f"{max(-t.amount, 0) / 100:18.2f} ",
                               f"{max(t.amount, 0) / 100:18.2f} ", t.ref.ljust(16), f"{t.balance / 100:18.2f}  "]))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _wrap(text: str, width: int = 40) -> list[str]:
    """HDFC cuts a narration at a fixed length, in the middle of a word or at a space."""
    return [text[i:i + width] for i in range(0, len(text), width)]


class _Sheet:
    """One PDF, written line by line from the top of each page."""

    def __init__(self, path: Path, size: tuple[float, float]):
        from reportlab.pdfgen import canvas

        self.width, self.height = size
        self.c = canvas.Canvas(str(path), pagesize=size)
        self.y = 0.0
        self.page = 0

    def text(self, x: float, s: str, align: str = "left", y: float | None = None, size: float = 7.5) -> None:
        self.c.setFont("Helvetica", size)
        draw = {"left": self.c.drawString, "right": self.c.drawRightString, "center": self.c.drawCentredString}[align]
        draw(x, self.height - (self.y if y is None else y), s)


# left and right edge of each column, in points
_COLS = [(24, 64), (68, 246), (250, 326), (330, 368), (372, 436), (440, 504), (508, 572)]


def write_pdf(path: Path, txns: list[DemoTxn], start: date = START, end: date = END) -> None:
    """The NetBanking PDF: letterhead and footer on every page, centred column titles on the first one only, columns
    divided by vertical lines, and narrations that go on below their row."""
    s = _totals(txns)
    doc = _Sheet(path, (596, 842))

    def letterhead() -> None:
        doc.page += 1
        for i, (left, right) in enumerate([("", f"Page No .: {doc.page}"), ("", "Account Branch : EXAMPLE"),
                                           ("MR ARJUN MEHTA", "City : BENGALURU 560000"), ("1 EXAMPLE STREET", "Currency : INR"),
                                           ("BENGALURU 560000", f"Account No : {ACCOUNT_NO} OTHER"),
                                           ("", "RTGS/NEFT IFSC : HDFC0000001 MICR : 560240002")]):
            doc.text(24, left, y=30 + i * 11)
            doc.text(330, right, y=30 + i * 11)
        doc.text(24, f"From : {start:%d/%m/%Y}", y=104)
        doc.text(150, f"To : {end:%d/%m/%Y}", y=104)
        doc.text(420, "Statement of account", y=104)
        doc.y = 122

    def finish() -> None:
        for left, _ in _COLS[1:]:
            doc.c.line(left - 2, doc.height - 112, left - 2, doc.height - doc.y)
        doc.c.rect(22, doc.height - doc.y, 552, doc.y - 112)
        for i, line in enumerate(["*Closing balance includes funds earmarked for hold and uncleared funds",
                                  "Contents of this statement will be considered correct if no error is reported within 30 days of "
                                  "receipt of statement.", "HDFC BANK LIMITED", BANNER]):
            doc.text(24, line, y=788 + i * 9, size=6)
        doc.c.showPage()

    letterhead()
    for (x0, x1), title in zip(_COLS, ["Date", "Narration", "Chq./Ref.No.", "Value Dt", "Withdrawal Amt.", "Deposit Amt.",
                                       "Closing Balance"]):
        doc.text((x0 + x1) / 2, title, "center")
    doc.y += 16
    for t in txns:
        for n, part in enumerate(_wrap(t.narration)):
            if doc.y > 765:  # also in the middle of a narration
                finish()
                letterhead()
            if n == 0:
                day = f"{t.date:%d/%m/%y}"
                for i, cell in [(0, day), (2, t.ref), (3, day)]:
                    doc.text(_COLS[i][0], cell, size=6)
                doc.text(_COLS[4 if t.amount < 0 else 5][1], money(abs(t.amount)), "right", size=6)
                doc.text(_COLS[6][1], money(t.balance), "right", size=6)
            doc.text(_COLS[1][0], part, size=6)
            doc.y += 11
        doc.y += 5
    if doc.y > 700:
        finish()
        letterhead()
    doc.y += 14
    doc.text(68, "STATEMENT SUMMARY :-")
    doc.y += 14
    values = [money(s["opening"]), str(s["dr"]), str(s["cr"]), money(s["debits"]), money(s["credits"]), money(s["closing"])]
    for i, (title, value) in enumerate(zip(["Opening Balance", "Dr Count", "Cr Count", "Debits", "Credits", "Closing Bal"], values)):
        doc.text(110 + i * 84, title, "center")
        doc.text(110 + i * 84, value, "center", y=doc.y + 12)
    doc.y += 34
    doc.text(68, "Generated On: 01-Nov-2026 09:00")
    doc.text(330, "Requesting Branch Code: NET")
    doc.y += 10
    finish()
    doc.c.save()


def write_pdf_mailed(path: Path, txns: list[DemoTxn], start: date = START, end: date = END) -> None:
    """The PDF behind the mailed link: no lines at all, dates with four-digit years, 0.00 on the unused side, and
    narrations centred on their row, so they start above it."""
    s = _totals(txns)
    doc = _Sheet(path, (842, 595))
    cols = [(24, 74), (80, 290), (300, 390), (420, 470), (500, 590), (610, 690), (710, 800)]
    pages: list[list[DemoTxn]] = [[]]
    room = 0.0
    for t in txns:
        need = 10 * len(_wrap(t.narration)) + 9
        if room + need > 400:
            pages.append([])
            room = 0
        pages[-1].append(t)
        room += need
    for n, rows in enumerate(pages, start=1):
        doc.text(740, f"Page {n} of {len(pages)}", y=24)
        for i, (left, right) in enumerate([("Mr Arjun Mehta", "City : Bengaluru 560000"),
                                           ("1 Example Road", f"Account number : {ACCOUNT_NO} OTHER"),
                                           (f"Statement From : {start:%d/%m/%y}        TO : {end:%d/%m/%y}", "")]):
            doc.text(24, left, y=38 + i * 11)
            doc.text(420, right, y=38 + i * 11)
        doc.y = 84
        if n == 1:
            for (x0, x1), title in zip(cols, ["Date", "Narration", "Chq. / Ref No.", "Value Date", "Withdrawal Amount",
                                              "Deposit Amount", "Closing Balance"]):
                doc.text(x0 if x1 < 480 else x1, title, "left" if x1 < 480 else "right")
        doc.y += 20
        for t in rows:
            parts = _wrap(t.narration)
            middle = doc.y + 10 * (len(parts) - 1) / 2
            for i, part in enumerate(parts):
                doc.text(cols[1][0], part, y=doc.y + 10 * i)
            for i, cell in [(0, f"{t.date:%d/%m/%Y}"), (2, t.ref.lstrip("0")), (3, f"{t.date:%d/%m/%Y}")]:
                doc.text(cols[i][0], cell, y=middle)
            for i, paise in [(4, max(-t.amount, 0)), (5, max(t.amount, 0)), (6, t.balance)]:
                doc.text(cols[i][1], money(paise), "right", y=middle)
            doc.y += 10 * len(parts) + 9
        if n == len(pages):
            doc.y += 12
            doc.text(80, "STATEMENT SUMMARY :-")
            doc.y += 13
            values = [money(s["opening"]), str(s["dr"]), str(s["cr"]), money(s["debits"]), money(s["credits"]), money(s["closing"])]
            for i, (title, value) in enumerate(zip(["Opening Balance", "Dr Count", "Cr Count", "Debits", "Credits",
                                                    "Closing Balance"], values)):
                doc.text(130 + i * 110, title, "center")
                doc.text(130 + i * 110, value, "center", y=doc.y + 12)
            doc.y += 30
            doc.text(400, "**END OF STATEMENT**", "center")
        doc.text(400, "HDFC BANK LIMITED", "center", y=560)
        doc.text(400, BANNER, "center", y=572, size=6)
        doc.c.showPage()
    doc.c.save()


FORMATS = {"hdfc.xls": write_xls, "hdfc.txt": write_delimited, "hdfc.pdf": write_pdf, "hdfc-mailed.pdf": write_pdf_mailed}
