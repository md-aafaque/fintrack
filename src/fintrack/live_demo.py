"""The live demo:  fin demo --serve   (a public, read-only website with made-up data).

It needs no key and listens on every network interface, so it must never show anything but the synthetic
data. That is enforced here, apart from the private server, whose own checks stay as they are:
- `fin demo` seals the folder it builds: the seal lists every file with its fingerprint. A folder that has no
  seal, or that changed since, isn't served.
- The transactions are also compared with the generated ones.
- All of this is checked again as soon as anything in the folder changes.
- Every request that could write is refused. Ask is the only POST request that gets through.

There is no AI model on such a server. Ask replays what the model replied to a few questions when they were
recorded (evals/record_demo.py), and the usual code works out the numbers.
"""

from __future__ import annotations

import hashlib
import json
import os
import signal
import sys
import threading
from collections import Counter
from dataclasses import replace
from datetime import date
from http.server import ThreadingHTTPServer
from pathlib import Path

from . import __version__
from .config import Config, load_config
from .demo import generate
from .ledger import load_ledger
from .server import WEB, ApiError, App, make_handler

SEAL = ".fintrack-demo.json"
RECORDED = Path(__file__).with_name("live_demo.json")
SOURCE = "https://github.com/md-aafaque/fintrack"
TODAY = date(2026, 11, 1)  # the day after the last transaction, so "last month" always means October 2026
READ_ONLY = "This demo is read-only, so nothing was changed. On your own computer this works."


# --------------------------------------------------------------------------- the demo folder

def _fingerprints(root: Path) -> dict[str, str]:
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*")) if p.is_file() and p != root / SEAL}


def seal(root: Path) -> None:
    """Called by `fin demo` when the folder is finished."""
    text = json.dumps({"made_by": f"fintrack {__version__}", "files": _fingerprints(root)}, indent=1)
    (root / SEAL).write_text(text + "\n", encoding="utf-8")


def _made_up() -> Counter:
    return Counter((t.date.isoformat(), t.amount, t.balance) for t in generate())


def _in_ledger(cfg: Config) -> Counter:
    ledger = load_ledger(cfg)
    if ledger.empty:
        return Counter()
    paise = {c: (ledger[c].fillna(0) * 100).round().astype("int64") for c in ("debit", "credit", "balance")}
    return Counter(zip(ledger["date"], paise["credit"] - paise["debit"], paise["balance"]))


def check(root: Path) -> Config:
    """The demo's settings, if the folder holds what `fin demo` wrote and nothing else."""
    refuse = f"Not starting the live demo: {root} "
    remedy = " Use another folder with --dir, or rebuild this one with --reset, which deletes what is in it."
    if not (root / SEAL).is_file():
        raise ValueError(refuse + "wasn't made by this version of `fin demo`, so it could hold real data." + remedy)
    sealed, now = json.loads((root / SEAL).read_text(encoding="utf-8"))["files"], _fingerprints(root)
    changed = sorted(name for name in sealed.keys() | now.keys() if sealed.get(name) != now.get(name))
    if changed:
        more = f" and {len(changed) - 3} more" if len(changed) > 3 else ""
        raise ValueError(refuse + f"was changed after it was made ({', '.join(changed[:3])}{more})." + remedy)
    cfg = load_config(root)
    if _in_ledger(cfg) != _made_up():
        raise ValueError(refuse + "has other transactions than the made-up ones." + remedy)
    return cfg


def check_disposable(root: Path) -> None:
    """Before `fin demo --reset` deletes what is in a folder: is it a demo, with nothing else in it?"""
    files = [p for sub in ("inbox", "statements") for p in sorted((root / sub).rglob("*")) if p.is_file()]
    other = [p.name for p in files if "SAMPLE " not in p.name]
    ledger = _in_ledger(replace(load_config(root), data_dir=root / "data"))  # what is deleted, wherever config.toml points
    real = (ledger - _made_up()).total()
    if other or real:
        found = other[:3] + ([f"{real} transactions that aren't made up"] if real else [])
        raise ValueError(f"Nothing was deleted: {root} holds more than a demo ({', '.join(found)}).")
    if not (files or ledger or (root / SEAL).exists()):
        raise ValueError(f"Nothing was deleted: {root} doesn't look like a demo. Choose a new folder with --dir.")


# --------------------------------------------------------------------------- the website

class Recording:
    """Stands in for the model: gives back what it replied when the question was recorded."""

    def __init__(self, replies: list[str]):
        self.replies = list(replies)

    def chat(self, messages, schema=None, temperature=0.0, max_tokens=None) -> str:
        return self.replies.pop(0)


class DemoApp(App):
    def __init__(self, root: Path):
        super().__init__(load_config(root))
        self._seen: dict[Path, int] | None = None
        self.load()  # refuses any folder but an untouched demo
        recorded = json.loads(RECORDED.read_text(encoding="utf-8"))
        self.model = recorded["model"]
        self.answers = self._replay(recorded["replies"])
        self.pages: dict[str, tuple[bytes, str]] = {}  # replies to GET requests, which never change

    def load(self):
        seen = {p: p.stat().st_mtime_ns for p in self.cfg.root.rglob("*")}
        if seen != self._seen:  # the first time, or something in the folder was touched since
            check(self.cfg.root)
            self._seen = seen
        return super().load()

    def today(self) -> date:
        return TODAY

    def ai_status(self) -> dict:
        return {"state": "recorded", "model": self.model}

    def meta(self, q) -> dict:
        return super().meta(q) | {"demo": {"source": SOURCE, "questions": list(self.answers)}}

    def settings(self, q) -> dict:
        return super().settings(q) | {"data_dir": "", "reports_dir": ""}  # a visitor needn't know the server's folders

    def reports(self, q) -> dict:
        return super().reports(q) | {"folder": ""}

    def _replay(self, recorded: dict[str, list[str]]) -> dict[str, dict]:
        from .ask import Asker

        _, edf, cats = self.load()
        asker, answers = Asker(None, edf, cats, TODAY, self.cfg.report.fy_start_month), {}
        for question, replies in recorded.items():
            asker.client, asker.history = Recording(replies), []  # every question stands alone
            answers[question] = self.answer_json(asker.ask(question))
        asker.conn.close()
        return answers

    def ask(self, body: dict) -> dict:
        def plain(text: str) -> str:
            return " ".join("".join(c if c.isalnum() else " " for c in text.lower()).split())

        question = body.get("question") if isinstance(body, dict) else None
        if not isinstance(question, str) or not plain(question):
            raise ApiError("Type a question")
        for known, answer in self.answers.items():
            if plain(known) == plain(question):
                return answer
        return {"text": "This demo has no AI model, so it only knows the questions below. On your own computer, "
                        "fintrack runs the model locally and you can ask anything.",
                "mode": "demo", "sql": None, "understood": None, "columns": [], "rows": []}


def make_demo_handler(app: DemoApp):
    class Handler(make_handler(app, set())):
        timeout = 20  # seconds that a visitor may take to send a request

        def _host_ok(self) -> bool:
            return True  # a website is reached under whatever name its host gives it

        def _token_ok(self, query: dict) -> bool:
            return True

        def _read_body(self) -> bytes:
            size = self.headers.get("Content-Length") or "0"
            if not size.isdecimal() or int(size) > 10_000:
                raise ApiError("Request too large", 413)
            try:
                return self.rfile.read(int(size))
            except TimeoutError:
                raise ApiError("Request timed out", 408) from None

        def do_HEAD(self):  # link checkers
            self._handle("GET")

        def _handle(self, method: str):
            path = self.path.partition("?")[0]
            try:
                if method != "GET" and path != "/api/ask":
                    self._read_body()
                    raise ApiError(READ_ONLY, 403)
                if path.startswith(("/api/", "/reports/")):
                    app.load()
            except ApiError as exc:
                return self._json({"error": str(exc)}, exc.status)
            except ValueError as exc:
                print(exc, file=sys.stderr)
                return self._json({"error": "The demo's data was changed, so it isn't shown any more."}, 503)
            if method == "GET" and self.path in app.pages:
                return self._send(200, *app.pages[self.path])
            super()._handle(method)

        def _index(self, query: dict):
            html = (WEB / "index.html").read_text(encoding="utf-8").replace("__FIN_TOKEN__", "")
            self._send(200, html.encode("utf-8"), "text/html; charset=utf-8")

        def _send(self, status: int, body: bytes, ctype: str, extra: dict | None = None):
            if (self.command == "GET" and status == 200 and self.path.startswith("/api/")
                    and len(body) < 50_000 and len(app.pages) < 500):
                app.pages[self.path] = (body, ctype)
            # keep it out of search results: the made-up owner shares a name with real people
            super()._send(status, body, ctype, {"X-Robots-Tag": "noindex"} | (extra or {}))

    return Handler


class Server(ThreadingHTTPServer):
    allow_reuse_address = os.name != "nt"  # Windows would then share a port that another program uses
    request_queue_size = 64

    def handle_error(self, request, client_address):
        if not isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)):  # a visitor who left is no error
            super().handle_error(request, client_address)


def serve(root: Path, port: int | None = None, say=print) -> None:
    app = DemoApp(root)
    port = port or int(os.environ.get("PORT") or 8000)
    try:
        httpd = Server(("0.0.0.0", port), make_demo_handler(app))
    except OSError as exc:
        raise ValueError(f"Can't use port {port} ({exc.strerror}). Choose another one with --port.") from exc
    say(f"The live demo is running at http://localhost:{port}/  (made-up data, read-only; Ctrl+C to stop)")
    if threading.current_thread() is threading.main_thread():
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))  # how a host stops a container
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
