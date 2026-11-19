import json

import pandas as pd
import pytest

from fintrack.categorize import (
    Categorizer,
    llm_queue,
    load_categories,
    load_merchants,
    suggest_with_llm,
    upsert_merchants,
)
from fintrack.ledger import load_ledger
from fintrack.narration import display_name, looks_like_person, parse_narration


@pytest.mark.parametrize("narration, channel, name", [
    ("UPI/ZOMATO LTD/512345678901/UPI", "UPI", "ZOMATO"),
    ("UPI/Mr JOHN DOE/312345678901/Payment from Ph", "UPI", "JOHN DOE"),
    ("IMPS-512345678901-ARJUN MEHTA-HDFC-XXXXXXX1234-rent", "IMPS", "ARJUN MEHTA"),
    ("NEFT INW-ACMETECH SOLUTIONS-SALARY APR 2025-N123456789", "NEFT", "ACMETECH SOLUTIONS"),
    ("PCD/4321/AVENUE SUPERMARTS LTD/BANGALORE", "CARD", "AVENUE SUPERMARTS"),
    ("ATW-512345XXXXXX4321-S1ANBG12-BANGALORE", "ATM", "ATM CASH"),
    ("Int.Pd:XXXXXX4321:01-04-2025 to 30-06-2025", "INTEREST", "BANK INTEREST"),
    ("SWEEP TRF TO FD 9876543210", "SWEEP", "SWEEP FD"),
    ("BBPS/BESCOM/512345678901/ELECTRICITY BILL", "BILLPAY", "BESCOM"),
    ("UPI/HEADS UP FOR TAILS/512345678901/UPI", "UPI", "HEADS UP FOR TAILS"),
    ("UPI-ZOMATO-ZOMATO.ORDER@PTYBL-YESB0PTMUPI-512345678901-PAYMENT", "UPI", "ZOMATO"),
    ("MB:SENT TO RAHUL SHARMA", "TRANSFER", "RAHUL SHARMA"),
    ("DEBIT CARD ANNUAL FEE 4321", "CHARGES", "BANK CHARGES"),
])
def test_parse_narration(narration, channel, name):
    p = parse_narration(narration)
    assert (p.channel, p.counterparty) == (channel, name)
    assert p.key == name.replace(" ", "")


def test_vpa_is_extracted():
    assert parse_narration("UPI-ZOMATO-ZOMATO.ORDER@PTYBL-YESB0PTMUPI-5123-PAY").vpa == "zomato.order@ptybl"


def test_display_name_keeps_acronyms():
    assert display_name("HPCL KORAMANGALA") == "HPCL Koramangala"
    assert display_name("ICCL MF SIP") == "ICCL MF SIP"
    assert display_name("RAMESH KUMAR") == "Ramesh Kumar"
    assert display_name("MANJUNATHA S") == "Manjunatha S"


@pytest.mark.parametrize("name, expected", [
    ("RAHUL KUMAR SHARMA", True), ("MANJUNATHA S", True), ("SHREE BALAJI ENTERPRISES", False),
    ("SWIGGY", False), ("ZOMATO ONLINE", False), ("A B C D E", False),
])
def test_person_heuristic(name, expected):
    assert looks_like_person(name) is expected


@pytest.mark.parametrize("narration, amount, category", [
    ("UPI/SWIGGY INSTAMART/1/UPI", -450, "Groceries"),
    ("UPI/SWIGGY/1/UPI", -450, "Food & Dining"),
    ("UPI/SWIGGY/1/REFUND", 450, "Food & Dining"),
    ("ACH D- HDFC AMC-123456", -5000, "Investments"),
    ("DEBIT CARD AMC CHARGES", -236, "Fees & Charges"),
    ("UPI/GOOGLE YOUTUBE/1/YouTube Premium", -149, "Subscriptions"),
    ("Int.Pd:XXXX1234:01-04-2025 to 30-06-2025", 812.5, "Interest"),
    ("SWEEP TRF TO FD 9876543210", -50000, "Self Transfer"),
    ("UPI/RAMESH KUMAR/1/rent", -22000, "Rent & Home"),
    ("NEFT INW-INCOME TAX REFUND-CPC", 6840, "Other Income"),
    ("NACH-DR-HDFC LIFE INSURANCE-1", -18500, "Insurance"),
    ("UPI/CRED CLUB/1/credit card bill", -9000, "Credit Card Bill"),
    ("ATW-512345XXXXXX4321-S1ANBG12-BANGALORE", -2000, "Cash Withdrawal"),
    ("PCD/4321/HPCL KORAMANGALA/BANGALORE", -1500, "Fuel"),
    ("UPI/UNKNOWN THING LLP/1/UPI", -999, "Uncategorized"),
])
def test_default_rules(project, narration, amount, category):
    engine, warnings = Categorizer.from_config(project)
    assert not warnings
    p = parse_narration(narration)
    cat, source, _ = engine.classify("x", narration, p.counterparty, p.key, p.channel, amount)
    assert cat == category, (cat, source)


def test_precedence(project):
    engine, _ = Categorizer.from_config(project)
    engine.llm_map["ZOMATO"] = "Shopping"
    p = parse_narration("UPI/ZOMATO LTD/1/UPI")
    assert engine.classify("t1", "UPI/ZOMATO LTD/1/UPI", p.counterparty, p.key, p.channel, -300)[:2] == (
        "Food & Dining", "rule")  # rules beat LLM guesses
    engine.user_map["ZOMATO"] = "Entertainment"
    assert engine.classify("t1", "UPI/ZOMATO LTD/1/UPI", p.counterparty, p.key, p.channel, -300)[:2] == (
        "Entertainment", "user")  # your labels beat rules
    engine.overrides["t1"] = ("Travel", "office trip")
    assert engine.classify("t1", "UPI/ZOMATO LTD/1/UPI", p.counterparty, p.key, p.channel, -300) == (
        "Travel", "override", "office trip")  # per-transaction fix beats everything
    q = parse_narration("IMPS-5123-ARJUN MEHTA-HDFC-XX1234-x")
    assert engine.classify("t2", "IMPS-5123-ARJUN MEHTA-HDFC-XX1234-x", q.counterparty, q.key, q.channel,
                           -15000)[:2] == ("Self Transfer", "owner")
    r = parse_narration("UPI/PRIYA NAIR/1/UPI")
    assert engine.classify("t3", "UPI/PRIYA NAIR/1/UPI", r.counterparty, r.key, r.channel, -500)[:2] == (
        "People", "heuristic")


def test_user_label_is_never_overwritten_by_llm():
    m = pd.DataFrame(columns=["key", "name", "category", "source", "confidence", "updated", "example"])
    m = upsert_merchants(m, [{"key": "K", "name": "K", "category": "Rent & Home", "source": "user"}])
    m = upsert_merchants(m, [{"key": "K", "name": "K", "category": "People", "source": "llm"}])
    assert m.loc[m["key"] == "K", "category"].iat[0] == "Rent & Home"


class FakeLLM:
    """Stands in for Ollama: labels by keyword and answers in the requested JSON shape."""

    def __init__(self):
        self.calls = 0

    def chat_json(self, system, user, schema, max_tokens=None):
        self.calls += 1
        allowed = schema["properties"]["results"]["items"]["properties"]["category"]["enum"]
        lines = [l for l in user.split("Counterparties:\n")[1].splitlines() if l.strip()]
        results = []
        for line in lines:
            idx = int(line.split(".")[0])
            cat = "Shopping" if "BALAJI" in line else "People"
            results.append({"id": idx, "category": cat if cat in allowed else "Uncategorized", "confidence": 0.8})
        results.append({"id": 99, "category": "Not A Category", "confidence": 1})  # junk is ignored
        return json.loads(json.dumps({"results": results}))


def test_llm_labelling_round_trip(project_copy):
    cfg = project_copy
    led = load_ledger(cfg)
    queue = llm_queue(led, load_merchants(cfg))
    assert "SHREEBALAJIENTERPRISES" in set(queue["key"])
    cats, _ = load_categories(cfg)
    client = FakeLLM()
    got = suggest_with_llm(client, cats, queue, batch_size=2)
    assert client.calls == (len(queue) + 1) // 2
    labels = {e["key"]: e["category"] for e in got}
    assert labels["SHREEBALAJIENTERPRISES"] == "Shopping"
    merchants = upsert_merchants(load_merchants(cfg), got)
    assert llm_queue(led, merchants).empty  # nothing is asked twice
