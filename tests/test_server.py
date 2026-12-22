import json
import re
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from fintrack.ledger import load_ledger
from fintrack.printing import find_browser
from fintrack.server import App, make_handler, set_self_names
from fintrack.util import FileLockedError


@pytest.fixture
def live(project_copy):
    app = App(project_copy)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), None)
    port = httpd.server_address[1]
    httpd.RequestHandlerClass = make_handler(app, {f"127.0.0.1:{port}", f"localhost:{port}"})
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{port}"
    html = urllib.request.urlopen(base + "/").read().decode()
    token = re.search(r'name="fin-token" content="([^"]+)"', html).group(1)

    def call(path, body=None, token_on=True, raw=None):
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        req = urllib.request.Request(base + path, data=data, headers={"X-Fin-Token": token} if token_on else {})
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, (json.loads(r.read() or b"{}") if "json" in r.headers.get("Content-Type", "") else r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    yield call, app
    httpd.shutdown()


def test_api_requires_token(live):
    call, _ = live
    assert call("/api/meta", token_on=False)[0] == 401
    status, meta = call("/api/meta")
    assert status == 200 and meta["count"] == 1100 and meta["default_period"] == "2026-10"


def test_other_host_names_are_refused(live):
    """A website you visit could point its own name at 127.0.0.1 and read the replies."""
    _, app = live
    handler = make_handler(app, {"localhost:8765"})
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    req = urllib.request.Request(f"http://127.0.0.1:{httpd.server_address[1]}/api/meta",
                                 headers={"Host": "evil.example", "X-Fin-Token": app.token})
    with pytest.raises(urllib.error.HTTPError, match="403"):
        urllib.request.urlopen(req)
    httpd.shutdown()


def test_a_browser_that_left_is_no_error(live, monkeypatch, capfd):
    call, app = live

    def gone(_q):
        raise ConnectionAbortedError

    monkeypatch.setattr(app, "meta", gone)
    with pytest.raises(ConnectionError):  # nothing is sent any more
        call("/api/meta")
    assert "Traceback" not in capfd.readouterr().err


def test_a_file_that_is_open_elsewhere(live, monkeypatch):
    call, app = live

    def locked(_body):
        raise FileLockedError("Close it and retry.")

    monkeypatch.setattr(app, "undo", locked)
    assert call("/api/undo", {}) == (400, {"error": "Close it and retry."})


def test_overview_and_transactions(live):
    call, _ = live
    status, ov = call("/api/overview?period=2026-10")
    assert status == 200 and ov["kpis"]["spend"]["cur"] > 0 and ov["categories"]
    status, tx = call("/api/transactions?category=Food+%26+Dining&period=2026-10&limit=5")
    assert status == 200 and tx["total"] > 5 and len(tx["rows"]) == 5
    assert call("/api/overview?period=2019-01")[0] == 400  # no data -> clear error


def test_recategorise_one_and_payee(live, project_copy):
    call, _ = live
    tx = call("/api/transactions?q=INDIGO&limit=1")[1]["rows"][0]
    assert call(f"/api/transactions/{tx['id']}/category", {"category": "Entertainment", "scope": "one"})[1]["updated"] == 1
    led = load_ledger(project_copy).set_index("txn_id")
    assert led.loc[tx["id"], "category"] == "Entertainment"
    status, res = call("/api/payees/label", {"key": "SHREEBALAJIENTERPRISES", "category": "Shopping"})
    assert status == 200 and res["updated"] >= 1
    assert call("/api/payees/label", {"key": "SHREEBALAJIENTERPRISES", "category": "Nope"})[0] == 400


def test_upload_rejects_unsupported_files(live):
    call, _ = live
    assert call("/api/upload?name=evil.exe", raw=b"MZ")[0] == 400


def test_settings_round_trip(live, project_copy):
    call, _ = live
    status, s = call("/api/settings", {"self_names": ["arjun mehta"], "budgets": {"Food & Dining": 8000}})
    assert status == 200 and s["self_names"] == ["ARJUN MEHTA"] and s["budgets"] == {"Food & Dining": 8000.0}
    assert '"ARJUN MEHTA"' in (project_copy.root / "config.toml").read_text(encoding="utf-8")


def test_set_self_names_keeps_comments(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text('[owner]\n# my comment\nself_names = []\n', encoding="utf-8")
    set_self_names(p, ["A B"])
    assert p.read_text(encoding="utf-8") == '[owner]\n# my comment\nself_names = ["A B"]\n'


@pytest.mark.skipif(find_browser() is None, reason="needs Edge or Chrome")
def test_pdf_via_browser(live):
    call, _ = live
    status, r = call("/api/report", {"period": "2026-10", "layout": "phone"})
    assert status == 200
    status, pdf = call(r["url"])
    assert status == 200 and pdf[:5] == b"%PDF-"


def test_exploring_endpoints(live):
    call, _ = live
    st, tx = call("/api/transactions?q=swiggy+%3E500&limit=5")  # search syntax: text + amount
    assert st == 200 and tx["summary"]["count"] == tx["total"] > 5 and tx["monthly"]
    assert all(-r["amount"] > 500 and "SWIGGY" in r["narration"].upper() for r in tx["rows"])
    st, rng = call("/api/transactions?period=2026-03-01..2026-03-15&all=1")  # custom range, export (all rows)
    assert st == 200 and len(rng["rows"]) == rng["total"] > 0
    assert all("2026-03-01" <= r["date"] <= "2026-03-15" for r in rng["rows"])
    one = rng["rows"][0]
    st, t = call("/api/transaction?id=" + one["id"])
    assert st == 200 and t["id"] == one["id"] and t["payee_stats"]["count"] >= 1
    assert call("/api/transaction?id=0000000000000000")[0] == 404
    st, d = call(f"/api/day?date={one['date']}&around=1")
    assert st == 200 and len(d["days"]) == 3 and one["id"] in {r["id"] for day in d["days"] for r in day["rows"]}
    st, c = call("/api/calendar?month=2026-09")
    assert st == 200 and len(c["days"]) == 30 and c["month"] == "2026-09" and c["data_start"] <= "2026-09-01"
    st, up = call("/api/upcoming?days=31")
    assert st == 200 and up["items"] and up["series"][0]["date"] == up["as_of"]
    assert up["month_end"] is None or up["month_end"]["date"] > up["as_of"]
    assert call("/api/alerts?period=2026-10")[0] == 200 and call("/api/people")[1]["people"]
    assert call("/api/search?q=14+oct")[1]["day"] == "2026-10-14"
    st, cat = call("/api/category?name=" + "Food+%26+Dining" + "&period=2026")
    assert st == 200 and cat["total"] > 0 and cat["payees"] and cat["value_kind"] == "spend"
    assert call("/api/category?name=Nope")[0] == 404


def test_tags_notes_and_views(live, project_copy):
    call, _ = live
    rows = call("/api/transactions?q=swiggy&limit=3")[1]["rows"]
    ids = [r["id"] for r in rows]
    assert call("/api/tags", {"ids": ids[:2], "add": ["#Goa trip"]})[1]["updated"] == 2
    tags = call("/api/tags")[1]["tags"]
    assert [(t["tag"], t["count"]) for t in tags] == [("Goa trip", 2)]
    assert call("/api/transactions?tag=goa+trip")[1]["total"] == 2  # case-insensitive filter
    assert call("/api/transactions?q=%23goa")[1]["total"] == 2      # #tag in the search box
    # a note doesn't pin the category: relabelling the payee still moves the transaction
    assert call(f"/api/transactions/{ids[0]}/note", {"note": "team dinner"})[0] == 200
    call("/api/payees/label", {"key": rows[0]["payee_key"], "category": "Entertainment"})
    led = load_ledger(project_copy).set_index("txn_id")
    assert led.loc[ids[0], "category"] == "Entertainment" and led.loc[ids[0], "note"] == "team dinner"
    assert "Goa trip" in led.loc[ids[0], "tags"]  # tags survive re-categorising
    # remove + undo
    call("/api/tags", {"ids": ids[:2], "remove": ["goa trip"]})
    assert call("/api/tags")[1]["tags"] == []
    call("/api/undo", {})
    assert call("/api/tags")[1]["tags"][0]["count"] == 2
    assert call("/api/tags", {"ids": [], "add": ["x"]})[0] == 400
    # saved views
    views = call("/api/views", {"name": "Food over 500", "params": {"q": ">500", "category": "Food & Dining", "evil": "x"}})[1]["views"]
    assert views[0]["params"] == {"q": ">500", "category": "Food & Dining"}  # unknown keys dropped
    assert call("/api/views/delete", {"id": views[0]["id"]})[1]["views"] == []
    assert call("/api/views", {"name": "  ", "params": {}})[0] == 400


class SlowLLM:
    """Stands in for Ollama in the server: one canned spec per question, and notes overlapping calls."""
    active = overlaps = 0

    def __init__(self, cfg):
        pass

    def ensure_ready(self):
        pass

    def chat(self, messages, schema=None, temperature=0.0, max_tokens=None):
        SlowLLM.active += 1
        SlowLLM.overlaps += SlowLLM.active > 1
        time.sleep(0.15)
        SlowLLM.active -= 1
        return json.dumps({"metric": "spend", "period": "all", "compare": "none", "group_by": "none",
                           "categories": [], "payees": [], "top": 0})


@pytest.fixture
def fake_llm(monkeypatch):
    SlowLLM.active = SlowLLM.overlaps = 0
    monkeypatch.setattr("fintrack.server.Ollama", SlowLLM)
    return SlowLLM


def test_ask_keeps_answering_after_the_first_question(live, fake_llm):
    # every request runs on its own thread: the second question used to fail with
    # "SQLite objects created in a thread can only be used in that same thread"
    call, _ = live
    for q in ("How much have I spent?", "and in total?", "How much did I spend overall?"):
        status, body = call("/api/ask", {"question": q})
        assert status == 200, body
        assert "Spending" in body["understood"]


def test_questions_asked_together_are_answered_one_at_a_time(live, fake_llm):
    call, app = live
    results = []
    threads = [threading.Thread(target=lambda q=q: results.append(call("/api/ask", {"question": q})))
               for q in ("How much have I spent?", "What did I spend in all?", "Total spending?")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert [status for status, _ in results] == [200, 200, 200], results
    assert fake_llm.overlaps == 0  # one shared conversation and database: never two at once
    assert len(app._asker.history) == 3


def test_ask_sees_edits_and_keeps_the_conversation(live, fake_llm):
    call, app = live
    assert call("/api/ask", {"question": "How much have I spent?"})[0] == 200
    first = app._asker
    tx = call("/api/transactions?q=INDIGO&limit=1")[1]["rows"][0]
    assert call(f"/api/transactions/{tx['id']}/category", {"category": "Entertainment", "scope": "one"})[0] == 200
    assert call("/api/ask", {"question": "and in total?"})[0] == 200
    assert app._asker is not first  # answers come from the edited data...
    assert len(app._asker.history) == 2  # ...and a follow-up still knows what came before


def test_dismissed_alerts_stay_hidden(live):
    call, _ = live
    assert call("/api/alerts/dismiss", {"id": "abc123"})[1]["ok"]
    assert call("/api/undo", {})[1]["ok"]  # dismissing is undoable like any other change
