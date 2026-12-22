"""Turn raw bank narrations into a payment channel and a clean counterparty name.

Examples (Kotak, HDFC and other Indian banks):
    UPI/ZOMATO LTD/512345678901/UPI                -> UPI,  ZOMATO
    IMPS-512345678901-ARJUN MEHTA-HDFC-XXXX1234    -> IMPS, ARJUN MEHTA
    PCD/4321/AVENUE SUPERMARTS/BANGALORE           -> CARD, AVENUE SUPERMARTS
    ATW-512345XXXXXX4321-S1ANBG12-BANGALORE        -> ATM,  ATM CASH
    50100000009999-TPT-RENT SEPTEMBER-MEENA IYER   -> TRANSFER, MEENA IYER
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .util import norm_space

_CHANNELS: list[tuple[str, re.Pattern]] = [
    (name, re.compile(rx))
    for name, rx in [
        ("CHARGES", r"^FEE-|^\W*(IMPS|NEFT|RTGS|UPI)( P2[AM])? CHARGES?\b"),  # the fee for one of the channels below
        ("SWEEP", r"\bSWEEP\b|\bSWP\b|ACTIV ?MONEY"),
        ("UPI", r"\bUPI\b"),
        ("IMPS", r"\bIMPS\b"),
        ("NEFT", r"\bNEFT\b"),
        ("RTGS", r"\bRTGS\b"),
        ("ATM", r"^ATW\b|^EAW\b|^ATM\b|^ATL/|ATM ?WDL|CASH ?WDL|\bNWD\b|CASH WITHDRAWAL|\bATM\b"),
        ("NACH", r"\bNACH\b|\bACH\b|^ACH[CD]-|\bECS\b|MANDATE"),
        ("CHARGES", r"CHRG|CHARGES?\b|SMS ALERT|PENALTY|\bFEE\b|GST ON|ANNUAL FEE"),
        ("CARD", r"^PCD\b|^POS\b|\bPOS\b|DEBIT CARD|^ME DC SI\b|^VPS/|^VIN/|^IPS/|^MPS/|\bECOM\b"),
        ("INTEREST", r"INT\.? ?PD\b|INTEREST|\bSB ?INT\b|\bINT\.? ?CR\b"),
        ("CHEQUE", r"\bCHQ\b|CHEQUE|\bCLG\b|CLEARING"),
        ("BILLPAY", r"\bBBPS\b|BILL ?PAY|^BIL/"),
        ("CASH", r"CASH DEP|CASH DEPOSIT|BY CASH|\bCDM\b"),
        ("TRANSFER", r"^MB[:/ ]|^IB[:/ ]|MOBILE BANKING|NET ?BANKING|FUND TRANSFER|\bFT\b|\bTRF\b|\bTPT\b|TRANSFER"),
    ]
]

# Channels whose counterparty is always the bank itself.
_FIXED_NAMES = {"ATM": "ATM CASH", "INTEREST": "BANK INTEREST", "SWEEP": "SWEEP FD", "CHARGES": "BANK CHARGES"}

_GENERIC = {
    "UPI", "IMPS", "NEFT", "RTGS", "NACH", "ACH", "ECS", "P2A", "P2M", "P2P", "MB", "IB", "PCD", "POS", "ATW",
    "ATM", "DR", "CR", "D", "C", "INW", "INB", "INWARD", "OUTWARD", "REV", "RVSL", "REVERSAL", "REF", "REFNO",
    "NO", "NA", "PAYMENT", "PAY", "PAID", "SENT", "RECEIVED", "COLLECT", "REQUEST", "TRANSFER", "TRF", "FT",
    "TO", "FROM", "BY", "FOR", "VIA", "USING", "FUND", "FUNDS", "MOB", "MOBILE", "BANKING", "NET", "APP",
    "INTENT", "QR", "UPIINTENT", "OK", "NULL", "NONE", "TXN", "TRANSACTION", "CREDIT", "DEBIT", "AC", "A/C",
    "BBPS", "BIL", "BILLPAY",
}
_REMARKS = re.compile(r"PAYMENT FROM PH\w*|SENT USING \w+( UPI)?|PAID VIA \w+|NO REMARKS?")
_IFSC = re.compile(r"^[A-Z]{4}0[A-Z0-9]{6}$")
_VPA = re.compile(r"[A-Z0-9][A-Z0-9._]+@[A-Z][A-Z0-9]+")  # no '-': it separates fields in many narrations
_HONORIFIC = re.compile(r"^(MR|MRS|MS|MISS|DR|SHRI|SMT|KUM|KUMARI|M/S|MESSRS)\.?\s+")
_SUFFIX = re.compile(r"\s+(PVT\.?\s*LTD\.?|PRIVATE\s+LIMITED|PVT|LIMITED|LTD\.?|LLP|INC\.?|CORPORATION|CORP\.?)$")
_PREFIX_PHRASES = re.compile(
    r"\b(SENT TO|RECEIVED FROM|TRANSFER(RED)? (TO|FROM)|TRF (TO|FROM)|PAID TO|PAYMENT TO|FUNDS? TRANSFER( TO)?)\b"
)

# HDFC. Its fields are divided by "-", even if there is a "/" in the remark at the end.
_DASHED = re.compile(r"^(REV-)?UPI-|^IMPS-\d|^(NEFT|RTGS) (CR|DR)-|^ACH ?[CD]-|^\d{9,}-")
_CARD_ROW = re.compile(r"^(CRV POS|POS|ME DC SI)\s+\d{4,6}X+\d{4}\s+")  # a payment with the debit card
_CARD_BILL = re.compile(r"^(?:CC \d+X+|IB BILLPAY DR-\w+-\d+X+)(\d{4})\b")  # the bill of an HDFC credit card
_MASKED = re.compile(r"(?<![A-Z0-9])[X*]{3,}(\d{4})(?!\d)")

_BUSINESS_WORDS = set(
    """LTD PVT LIMITED LLP STORE STORES MART MARKET ENTERPRISE ENTERPRISES ENTERPRIZES TRADERS TRADING AGENCY
    AGENCIES SERVICE SERVICES SOLUTIONS TECHNOLOGIES TECHNOLOGY TECH INDUSTRIES FOOD FOODS RESTAURANT CAFE
    HOTEL HOTELS MEDICAL MEDICALS PHARMA PHARMACY CHEMISTS DRUGS CENTRE CENTER SHOP SHOPPE BAZAAR BAZAR MOTORS
    AUTO AUTOMOBILES ELECTRICALS ELECTRONICS HARDWARE CLINIC HOSPITAL SCHOOL COLLEGE ACADEMY INSTITUTE BANK
    FINANCE FINANCIAL CAPITAL INSURANCE TRAVELS TOURS TRAVEL CO CORP INC INDIA GROUP ASSOCIATES SONS BROTHERS
    BROS PETROL FUELS FUEL KIRANA GENERAL SUPER FRESH DAIRY SWEETS BAKERY BAKERS PAYMENTS WALLET MERCHANT
    ONLINE RETAIL INTERNATIONAL GLOBAL VENTURES EXPORTS IMPORTS DISTRIBUTORS SUPPLIERS SUPPLY CONSTRUCTION
    BUILDERS DEVELOPERS REALTY PROPERTIES FASHION GARMENTS TEXTILES JEWELLERS OPTICALS MOBILES COMMUNICATION
    COMMUNICATIONS NETWORK NETWORKS DIGITAL LABS STUDIO SALON PARLOUR GYM FITNESS PHOTO PRINTERS XEROX HUB
    POINT CORNER HOUSE PALACE BHAVAN BHANDAR KENDRA NIKETAN MANDIR SEVA TRUST FOUNDATION SOCIETY CLUB BAR
    KITCHEN EXPRESS WORLD ZONE PLAZA MALL CINEMA CINEMAS GAS WATER POWER ENERGY MILK FARM FARMS AGRO""".split()
)


@dataclass(frozen=True)
class Parsed:
    channel: str
    counterparty: str
    key: str  # spacing/punctuation-insensitive identity used for merchant labels
    vpa: str


def detect_channel(narration_upper: str) -> str:
    for name, rx in _CHANNELS:
        if rx.search(narration_upper):
            return name
    return "OTHER"


def name_key(name: str) -> str:
    """'Zomato Ltd' and 'ZOMATO  LTD' (or a PDF-wrapped 'ZOMA TO LTD') share one key."""
    return re.sub(r"[^A-Z0-9]", "", name.upper())


def clean_name(name: str) -> str:
    n = re.sub(r"[^A-Z0-9&.' ]", " ", name.upper())
    n = _HONORIFIC.sub("", norm_space(n))
    prev = None
    while prev != n:
        prev = n
        n = _SUFFIX.sub("", n).strip()
    return n[:40].strip(" .'&")


def _clean_token(token: str) -> str:
    """Drop filler words (UPI, NEFT, PAYMENT, TO...) from the ends of a token only, so
    'NEFT INW' disappears but 'HEADS UP FOR TAILS' and 'AMAZON PAY INDIA' stay intact."""
    token = _REMARKS.sub(" ", token)
    words = [w.strip(".,*#:") for w in re.split(r"[\s\-_]+", token) if w.strip(".,*#:")]
    while words and words[0] in _GENERIC:
        words.pop(0)
    while words and words[-1] in _GENERIC:
        words.pop()
    return " ".join(words)


def _name_like(t: str) -> bool:
    if len(t) < 2 or "@" in t:
        return False
    letters = sum(ch.isalpha() for ch in t)
    digits = sum(ch.isdigit() for ch in t)
    if letters < 2 or digits > letters:
        return False
    compact = t.replace(" ", "")
    if _IFSC.match(compact) or re.fullmatch(r"[X*]+\d*", compact):
        return False
    return True


def signature(narration: str) -> str:
    """Fallback identity for narrations without a recognisable name (letters only)."""
    words = [w for w in re.sub(r"[^A-Z ]", " ", narration.upper()).split() if w not in _GENERIC and len(w) > 1]
    return " ".join(words[:4])


def _fields(up: str) -> list[str]:
    """The fields of a narration, with those that can hold the name first."""
    body = re.sub(r"^(MB|IB)\s*[:/-]\s*", "", _CARD_ROW.sub("", up))
    if not _DASHED.match(body):
        body = _PREFIX_PHRASES.sub("/", body)
        return body.split("/") if "/" in body else re.split(r"\s*[-:|]\s*", body)
    fields = re.split(r"\s*-\s*", re.sub(r"^ACH ?[CD]-\s*(TP ACH )?", "", body))
    if fields[0] == "REV":  # REV, UPI, your account, the payee's UPI address: there is no name
        address = fields[3].split("@")[0] if len(fields) > 3 else ""
        return [re.sub(r"[\d._]+", " ", address), "REFUND"]
    if fields[1:2] == ["TPT"]:  # account, TPT, remark, name
        fields.reverse()
    return fields


def parse_narration(narration: str) -> Parsed:
    up = norm_space(narration).upper()
    channel = detect_channel(up)
    vm = _VPA.search(up)
    vpa = vm.group(0).lower() if vm else ""
    if channel in _FIXED_NAMES:
        name = _FIXED_NAMES[channel]
        return Parsed(channel, name, name_key(name), vpa)
    bill = _CARD_BILL.match(up)
    if bill:
        name = f"CREDIT CARD {bill.group(1)}"
        return Parsed("BILLPAY", name, name_key(name), vpa)

    for tok in _fields(up):
        cand = _clean_token(tok)
        if _name_like(cand):
            name = clean_name(cand)
            if name:
                return Parsed(channel, name, name_key(name), vpa)
    masked = _MASKED.search(up)
    name = f"ACCOUNT XX{masked.group(1)}" if masked else signature(up)
    return Parsed(channel, name, name_key(name), vpa)


# --------------------------------------------------------------------------- credit cards

# your payment of the bill, as opposed to a refund from a shop
_CARD_PAYMENT = re.compile(
    r"THANK ?YOU|\b(PAYMENT|PYMT|PMT) (RECEIVED|RECD)\b|^AUTO ?(PAY|DEBIT)\b|^BBPS\b|^BPPY\b|^CC ?PAYMENT|^CREDIT CARD PAYMENT|"
    r"^(NET ?BANKING|TELE|IMPS|NEFT|RTGS|UPI|NB|MB|IB|ONLINE|MOBILE ?BANKING) (TRANSFER|TRF|PAYMENT|PYMT|PMT)\b")
_CARD_FEE = re.compile(
    r"^[ICS]?GST\b|\b(ANNUAL|RENEWAL|JOINING|MEMBERSHIP|LATE( PAYMENT)?|OVER ?LIMIT|CASH ADVANCE|MARK ?UP|FINANCE|INTEREST|SERVICE|"
    r"PROCESSING|TRANSACTION|REDEMPTION|CARD)( \w+)? (FEES?|CHARGES?)\b|\bFUEL SURCHARGE\b|\bINTEREST\b")
_REF = re.compile(r"\s*\(?\bREF(ERENCE)?( ?NO)?[ .:#]*(#|\d{4}).*$")
_ABROAD = re.compile(r"\s+(USD|EUR|GBP|AED|SGD|THB|JPY|AUD|CAD|CHF|MYR|IDR|LKR|NPR)\s*[\d.,]+$")
_GATEWAY = re.compile(r"^(PYU|PAYU|RAZ|RAZORPAY|RSP|PTM|PAYTM|CAS|CASHFREE|CCA|CCAVENUE|BDSK|BILLDESK|PHONEPE|PAYPAL|SMEPAY|IND|INF)\s*\*\s*")
_CITY = re.compile(
    r"[\s,]+(MUMBAI|NAVI MUMBAI|THANE|(NEW )?DELHI|BANGALORE|BENGALURU|HYDERABAD|SECUNDERABAD|CHENNAI|KOLKATA|PUNE|GURGAON|GURUGRAM|"
    r"NOIDA|GHAZIABAD|FARIDABAD|AHMEDABAD|SURAT|VADODARA|JAIPUR|UDAIPUR|LUCKNOW|KANPUR|INDORE|BHOPAL|NAGPUR|NASHIK|PATNA|RANCHI|"
    r"BHUBANESWAR|GUWAHATI|CHANDIGARH|MOHALI|LUDHIANA|AMRITSAR|KOCHI|COCHIN|ERNAKULAM|THIRUVANANTHAPURAM|COIMBATORE|MADURAI|MYSORE|"
    r"MYSURU|MANGALORE|VISAKHAPATNAM|VIJAYAWADA|GOA|PANAJI)$")


def parse_card_narration(narration: str, amount: int) -> Parsed:
    """A purchase names the shop, often with a payment service before it and the city after it:
    'PYU*BIGBASKET BENGALURU' -> BIGBASKET, the same payee as in your bank account."""
    up = norm_space(narration).upper()
    if amount > 0 and _CARD_PAYMENT.search(up):
        return Parsed("BILLPAY", "CARD PAYMENT", "CARDPAYMENT", "")
    if _CARD_FEE.search(up):
        name = _FIXED_NAMES["CHARGES"]
        return Parsed("CHARGES", name, name_key(name), "")
    if up.startswith("UPI-") or up.startswith("UPI/"):  # a RuPay card, used like an account
        return parse_narration(narration)
    shop = _GATEWAY.sub("", _ABROAD.sub("", _REF.sub("", up)))
    shop = re.sub(r"[\s,]+IN(D)?$", "", shop)  # the country
    shop = _CITY.sub("", shop)
    shop = re.sub(r"^WWW[. ](.+?)[. ](COM|IN|CO|NET|ORG)\b.*$", r"\1", shop)
    name = clean_name(shop) or signature(up)
    return Parsed("CARD", name, name_key(name), "")


_ACRONYMS = set(
    """ATM UPI NEFT IMPS RTGS NACH ACH EMI GST BBPS MF SIP ICCL BSE NSE NPS PPF FD RD LIC HDFC ICICI SBI IDFC
    IRCTC HPCL BPCL IOCL KFC PVR INOX ACT BMRCL DMRC BESCOM BSNL MTNL OYO CRED LTD PVT LLP TCS HCL ITC UTI DSP
    AMC TV DTH BBQ KSRTC BMTC CESC TNEB KSEB BSES IGL MGL PNB BOB IDBI RBL AU UCO EPF EPFO ITR TDS CBDT CPC NSDL
    CDSL KYC OTT IPL VI SMS""".split()
)


def display_name(name: str) -> str:
    """'HPCL KORAMANGALA' -> 'HPCL Koramangala', 'ICCL MF SIP' -> 'ICCL MF SIP', 'RAMESH KUMAR' -> 'Ramesh Kumar'."""
    if not name or not name.isupper():
        return name
    out = []
    for w in name.split():
        letters = re.sub(r"[^A-Z]", "", w)
        if w in _ACRONYMS or (letters and not re.search(r"[AEIOUY]", letters)) or any(ch.isdigit() for ch in w):
            out.append(w)
        else:
            out.append(w[:1] + w[1:].lower())
    return " ".join(out)


def looks_like_person(name: str) -> bool:
    """'RAHUL KUMAR SHARMA' -> True; 'SHREE BALAJI ENTERPRISES' -> False (heuristic)."""
    words = name.split()
    if not 2 <= len(words) <= 4:
        return False
    for w in words:
        w = w.strip(".")
        if not w.isalpha() or len(w) > 15 or w in _BUSINESS_WORDS:
            return False
    return True
