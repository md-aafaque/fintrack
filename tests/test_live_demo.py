"""The live demo is a public website: it must show the made-up data, nothing else, and change nothing."""

import json
import shutil
import threading
import urllib.error
import urllib.request
from collections import Counter
from datetime import date

import pytest

from fintrack import live_demo
from fintrack.cli import main
from fintrack.config import load_config
from fintrack.demo import OWNER, generate
from fintrack.server import ROUTES, App
from fintrack.util import fmt_inr

RAW = generate()


@pytest.fixture(scope="module")
def demo(tmp_path_factory):
    """What `fin demo` makes on a computer without a browser."""
    root = tmp_path_factory.mktemp("live") / "demo"
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("fintrack.printing.find_browser", lambda: None)
        assert main(["demo", "--dir", str(root)]) == 0
    return root


@pytest.fixture
def demo_copy(demo, tmp_path):
    return shutil.copytree(demo, tmp_path / "demo")


@pytest.fixture(scope="module")
def site(demo):
    app = live_demo.DemoApp(demo)
    httpd = live_demo.Server(("127.0.0.1", 0), live_demo.make_demo_handler(app))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    def call(path, body=None, method=None):
        req = urllib.request.Request(f"http://127.0.0.1:{httpd.server_address[1]}{path}", data=body, method=method,
                                     headers={"Host": "demo.example.com"})
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, r.read(), r.headers
        except urllib.error.HTTPError as e:
            return e.code, e.read(), e.headers

    yield call
    httpd.shutdown()
    httpd.server_close()


@pytest.fixture
def started(monkeypatch):
    """Addresses that `fin demo --serve` listened on. Nothing really listens."""
    addresses = []

    class NoServer:
        def __init__(self, address, handler):
            addresses.append(address)

        def serve_forever(self):
            raise KeyboardInterrupt

        def server_close(self):
            pass

    monkeypatch.setattr(live_demo, "Server", NoServer)
    monkeypatch.setattr(live_demo.signal, "signal", lambda *_: None)
    monkeypatch.delenv("PORT", raising=False)
    return addresses


# --------------------------------------------------------------------------- only the demo's own folder

def add_transaction(root):
    path = root / "data" / "transactions.csv"
    lines = path.read_text(encoding="utf-8").splitlines()
    path.write_text("\n".join([*lines, lines[-1].replace("2026-10-31", "2026-11-02")]) + "\n", encoding="utf-8")


def add_and_seal(root):  # even a folder with a valid seal is compared with the made-up transactions
    add_transaction(root)
    live_demo.seal(root)


def other_data_folder(root):
    config = root / "config.toml"
    text = config.read_text(encoding="utf-8")
    assert 'data_dir    = "data"' in text
    config.write_text(text.replace('data_dir    = "data"', 'data_dir = "../real"'), encoding="utf-8")


@pytest.mark.parametrize("spoil, reason", [
    (lambda root: (root / live_demo.SEAL).unlink(), "wasn't made by this version of `fin demo`"),
    (add_transaction, "was changed after it was made (data/transactions.csv)"),
    (add_and_seal, "has other transactions than the made-up ones"),
    (other_data_folder, "was changed after it was made (config.toml)"),
    (lambda root: (root / "inbox" / "statement.pdf").write_bytes(b"%PDF"), "was changed after it was made (inbox/statement.pdf)"),
    (lambda root: (root / "data" / "budgets.csv").unlink(), "was changed after it was made (data/budgets.csv)"),
], ids=["no seal", "transaction added", "transaction added and sealed", "other data folder", "file added", "file missing"])
def test_any_other_folder_is_refused_and_left_alone(demo_copy, started, capsys, spoil, reason):
    spoil(demo_copy)
    before = live_demo._fingerprints(demo_copy)
    assert main(["demo", "--serve", "--dir", str(demo_copy)]) == 1
    assert reason in " ".join(capsys.readouterr().out.split())
    assert started == [] and live_demo._fingerprints(demo_copy) == before


def test_a_real_project_is_refused(imported_project, started):
    assert main(["demo", "--serve", "--dir", str(imported_project.root)]) == 1 and started == []


@pytest.mark.parametrize("change", [
    add_transaction,
    lambda root: (root / "data" / "annotations.csv").write_text("txn_id,note,tags\n", encoding="utf-8"),
    lambda root: (root / "reports" / "Money report 2026-11.pdf").write_bytes(b"%PDF"),
], ids=["transaction", "note", "report"])
def test_a_folder_changed_while_running_is_not_shown(demo_copy, change):
    app = live_demo.DemoApp(demo_copy)
    app.load()
    change(demo_copy)
    for _ in range(2):
        with pytest.raises(ValueError, match="was changed after it was made"):
            app.load()


def test_listens_where_a_host_expects_it(demo, started, monkeypatch):
    assert main(["demo", "--serve", "--dir", str(demo)]) == 0
    monkeypatch.setenv("PORT", "10000")
    assert main(["demo", "--serve", "--dir", str(demo)]) == 0
    assert main(["demo", "--serve", "--dir", str(demo), "--port", "9100"]) == 0
    assert started == [("0.0.0.0", 8000), ("0.0.0.0", 10000), ("0.0.0.0", 9100)]


# --------------------------------------------------------------------------- the website

def test_every_page_works_without_a_key(site, demo):
    before = live_demo._fingerprints(demo)
    status, html, headers = site("/")
    assert status == 200 and b'name="fin-token" content=""' in html and headers["X-Robots-Tag"] == "noindex"
    assert site("/", method="HEAD")[:2] == (200, b"")
    meta = json.loads(site("/api/meta")[1])
    assert meta["count"] == 1100 and meta["self_names"] == [OWNER] and meta["ai"]["state"] == "recorded"
    for path in [p for verb, p, _ in ROUTES if verb == "GET"] + ["/api/overview?period=2026-10", "/api/day?date=2026-10-03"]:
        status, body, _ = site(path)
        assert status in (200, 400, 404), path  # 400 and 404: this one needs a parameter
        assert demo.parent.name.encode() not in body, f"{path} shows where the server keeps its files"
    assert live_demo._fingerprints(demo) == before


def test_reports_can_be_opened(site):
    files = json.loads(site("/api/reports")[1])["files"]
    assert len(files) == 2
    assert all(site(f["url"])[1].startswith(b"%PDF") for f in files)


def test_nothing_can_be_changed(site, demo):
    before = live_demo._fingerprints(demo)
    row = json.loads(site("/api/transactions?limit=1")[1])["rows"][0]["id"]
    writes = [p for verb, p, _ in ROUTES if verb == "POST" and p != "/api/ask"]
    assert len(writes) > 15
    for path in [*writes, "/api/upload?name=a.csv", f"/api/transactions/{row}/category", f"/api/transactions/{row}/note"]:
        status, body, _ = site(path, b'{"category": "Travel", "scope": "one", "note": "x"}')
        assert status == 403 and json.loads(body)["error"] == live_demo.READ_ONLY, path
    assert site("/api/ask", b"x" * 20_000)[0] == 413
    assert live_demo._fingerprints(demo) == before


def test_time_stands_still(demo):
    app = live_demo.DemoApp(demo)
    period = app.period("last-month", app.load()[1])
    assert (period.start, period.end) == (date(2026, 10, 1), date(2026, 10, 31))
    assert App(load_config(demo)).today() == date.today()


# --------------------------------------------------------------------------- Ask

def money(*names, start=date(2026, 10, 1), end=date(2026, 10, 31), over=0):
    """What was paid to these payees, straight from the generated transactions."""
    return [-t.amount / 100 for t in RAW if start <= t.date <= end and t.amount < -over * 100
            and any(n in t.narration for n in names)]


def is_spending(t):  # not an investment, nor a transfer between the owner's accounts
    return not any(n in t.narration for n in ("ICCL MF SIP", "SWEEP TRF", OWNER))


def spent(start, end, days=range(7)):
    return -sum(t.amount for t in RAW if start <= t.date <= end and t.date.weekday() in days and is_spending(t)
                and (t.amount < 0 or t.narration.endswith("/REFUND"))) / 100


def ask(site, question):
    status, body, _ = site("/api/ask", json.dumps({"question": question}).encode())
    return status, json.loads(body)


def test_recorded_answers_agree_with_the_raw_transactions(site):
    year, fy = date(2026, 1, 1), date(2026, 4, 1)
    end = date(2026, 10, 31)
    received = sum(t.amount for t in RAW if t.date < fy and t.amount > 0 and is_spending(t)
                   and not t.narration.endswith("/REFUND")) / 100
    paid = Counter()
    for t in RAW:
        if t.date >= fy and t.amount < 0 and is_spending(t):
            paid["ATM" if t.narration.startswith("ATW") else t.narration.split("/")[1 + t.narration.startswith("PCD")]
                 if "/" in t.narration else t.narration] -= t.amount / 100
    expected = {
        "How much did I spend on food last month?":
            [sum(money("/SWIGGY/", "ZOMATO", "EATCLUB", "THIRD WAVE", "CHAI POINT", "MEGHANA", "TRUFFLES"))],
        "How much did I pay Swiggy vs Zomato in 2026?":
            [sum(money(n, start=year)) for n in ("/SWIGGY/", "SWIGGY INSTAMART", "ZOMATO")],
        "How many Swiggy orders over 500 did I have in October?": [len(money("SWIGGY", over=500))],
        "Compare my spending this year with last year": [spent(fy, end), spent(date(2025, 4, 1), date(2025, 10, 31))],
        "What were my 3 largest payments last month?": sorted(money(""), reverse=True)[:3],
        "Top 5 payees this financial year": [total for _, total in paid.most_common(5)],
        "My income and my spending in FY2025-26": [received, spent(date(2025, 4, 1), date(2026, 3, 31))],
        "How much did I spend on weekends last month?": [spent(date(2026, 10, 1), end, days=(5, 6))],
    }
    assert json.loads(site("/api/meta")[1])["demo"]["questions"] == list(expected)
    for question, numbers in expected.items():
        status, answer = ask(site, question)
        shown = answer["text"] + " " + " ".join(cell for row in answer["rows"] for cell in row)
        assert status == 200
        for n in numbers:
            assert (f": {n}." if "How many" in question else fmt_inr(n)) in shown, (question, n, shown)


def test_questions_are_recognised_however_they_are_typed(site):
    known = ask(site, "Top 5 payees this financial year")[1]
    assert ask(site, "  top 5 payees, this financial year?? ")[1] == known


@pytest.mark.parametrize("question", ["What is the meaning of life?", "'; DROP TABLE txns; --", "SELECT * FROM txns"])
def test_other_questions_get_an_honest_answer(site, monkeypatch, question):
    monkeypatch.setattr("fintrack.server.Ollama", None)  # would fail if anything asked a model
    status, answer = ask(site, question)
    assert status == 200 and answer["mode"] == "demo" and "no AI model" in answer["text"] and answer["rows"] == []


@pytest.mark.parametrize("body", [b"", b"[]", b'"text"', b"{}", b'{"question": 5}', b'{"question": " ?! "}', b"not json"])
def test_malformed_questions(site, body):
    assert site("/api/ask", body, method="POST")[0] == 400


# --------------------------------------------------------------------------- fin demo --reset

@pytest.fixture
def rebuilt(monkeypatch):
    folders = []
    monkeypatch.setattr("fintrack.cli._build_demo", lambda cfg, root, llm, con: folders.append(root) or 0)
    return folders


def test_reset_rebuilds_a_demo_that_was_used(demo_copy, rebuilt):
    (demo_copy / "data" / "overrides.csv").write_text("txn_id,category\n", encoding="utf-8")
    (demo_copy / live_demo.SEAL).unlink()  # a demo from fintrack 0.1 or 0.2
    assert main(["demo", "--reset", "--dir", str(demo_copy)]) == 0
    assert rebuilt == [demo_copy] and not (demo_copy / "data").exists()


@pytest.mark.parametrize("spoil, reason", [
    (add_transaction, "1 transactions that aren't made up"),
    (lambda root: (root / "statements" / "Kotak 2024.pdf").write_bytes(b"%PDF"), "Kotak 2024.pdf"),
], ids=["transaction", "statement"])
def test_reset_never_deletes_real_data(demo_copy, rebuilt, capsys, spoil, reason):
    spoil(demo_copy)
    before = live_demo._fingerprints(demo_copy)
    assert main(["demo", "--reset", "--dir", str(demo_copy)]) == 1
    said = " ".join(capsys.readouterr().out.split())
    assert "Nothing was deleted" in said and reason in said
    assert rebuilt == [] and live_demo._fingerprints(demo_copy) == before


def test_other_folders_are_not_taken_for_a_demo(tmp_path, rebuilt, capsys):
    (tmp_path / "work" / "reports").mkdir(parents=True)
    (tmp_path / "work" / "reports" / "thesis.pdf").write_bytes(b"%PDF")
    for args in (["--reset"], [], ["--serve"]):
        assert main(["demo", *args, "--dir", str(tmp_path / "work")]) == 1
    assert rebuilt == [] and (tmp_path / "work" / "reports" / "thesis.pdf").exists()
