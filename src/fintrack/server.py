"""Local web app:  fin ui   (stdlib HTTP server + a single-page app in fintrack/web).

Security model - this serves your bank data, so:
- binds to 127.0.0.1 only, unless you ask for --phone (home Wi-Fi)
- every API call carries a per-session secret; pages on other websites can't read it, so they
  can't talk to this server (CSRF), and the Host header is checked (DNS rebinding)
- in phone mode the secret must be in the link you open on the phone
"""

from __future__ import annotations

import json
import mimetypes
import re
import secrets
import shutil
import socket
import threading
import traceback
import webbrowser
from datetime import date
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

import pandas as pd

from . import __version__
from . import analytics as an
from . import dashboard
from .categorize import (
    UNCATEGORIZED,
    load_categories,
    load_merchants,
    load_overrides,
    recategorize,
    review_queue,
    run_ai_labelling,
    save_merchants,
    save_overrides,
    upsert_merchants,
)
from .config import Config, load_config
from .importer import inbox_files, run_import
from .ledger import load_imports, load_ledger
from .llm import LLMError, Ollama, find_ollama, ollama_incomplete
from .locking import DataLock, data_lock
from .narration import display_name
from .parsing import SUPPORTED_SUFFIXES
from .printing import PrintError
from .util import FileLockedError, account_label, write_csv_atomic

WEB = Path(__file__).parent / "web"


class ApiError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


class App:
    """Shared state for the server (one user, one project)."""

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.token = secrets.token_urlsafe(18)
        self.job: dict = {"state": "idle"}
        self._asker = None
        self._ask_lock = threading.Lock()

    def today(self) -> date:
        return date.today()

    @property
    def lock(self) -> DataLock:
        return data_lock(self.cfg)

    # ------------------------------------------------------------- data
    def load(self):
        """Ledger + enriched frame + categories, cached until the CSV files change."""
        def stamp(p: Path):
            return p.stat().st_mtime_ns if p.exists() else 0

        key = (stamp(self.cfg.transactions_csv), stamp(self.cfg.categories_csv))
        if getattr(self, "_cache_key", None) == key:
            return self._cache
        ledger = load_ledger(self.cfg)
        cats, _ = load_categories(self.cfg)
        edf = an.enrich(ledger, cats, self.cfg.report.fy_start_month) if not ledger.empty else None
        self._cache, self._cache_key = (ledger, edf, cats), key
        return self._cache

    def range_of(self, q: dict, edf: pd.DataFrame) -> tuple[date | None, date | None]:
        """start/end from ?start=&end= or ?period= (any period spec, incl. custom 'a..b')."""
        from .util import parse_date

        if q.get("start") or q.get("end"):
            return parse_date(q.get("start")), parse_date(q.get("end"))
        if q.get("period"):
            p = an.parse_period(q["period"], self.today(), self.cfg.report.fy_start_month)
            return p.start, p.end
        return None, None

    def recategorize(self, ledger: pd.DataFrame | None = None) -> pd.DataFrame:
        return recategorize(self.cfg, ledger)[0]

    def period(self, spec: str | None, edf: pd.DataFrame) -> an.Period:
        if spec:
            return an.parse_period(spec, self.today(), self.cfg.report.fy_start_month)
        last = an.last_day(edf)
        return an.month_period(last.year, last.month)

    # ------------------------------------------------------------- endpoints
    def meta(self, _q) -> dict:
        ledger, edf, cats = self.load()
        imports = load_imports(self.cfg)
        out = {
            "version": __version__,
            "categories": [{"name": c.name, "kind": c.kind, "description": c.description, "icon": c.icon}
                           for c in cats.values()],
            "undo": (getattr(self, "undo_state", None) or {}).get("label"),
            "count": int(len(ledger)),
            "inbox": [p.name for p in inbox_files(self.cfg)],
            "self_names": self.cfg.self_names,
            "ai": self.ai_status(),
            "review_count": 0,
        }
        if edf is not None:
            ds, de = dashboard.data_bounds(edf, imports)
            last = an.last_day(edf)
            out.update({
                "accounts": [{"key": a, "name": account_label(a)} for a in sorted(ledger["account"].unique())],
                "data": {"start": ds.isoformat(), "end": de.isoformat()},
                "periods": dashboard.period_options(ds, de, self.cfg.report.fy_start_month),
                "default_period": f"{last.year}-{last.month:02d}",
                "review_count": int(len(review_queue(ledger, load_merchants(self.cfg), 500))),
            })
        return out

    def ai_status(self) -> dict:
        if not self.cfg.llm.enabled:
            return {"state": "disabled", "model": self.cfg.llm.model}
        exe = find_ollama()
        if not exe:
            return {"state": "missing", "model": self.cfg.llm.model}
        client = Ollama(self.cfg.llm)
        if client.is_up():
            try:
                return {"state": "ready" if client.has_model() else "no-model", "model": self.cfg.llm.model}
            except LLMError:
                return {"state": "error", "model": self.cfg.llm.model}
        if ollama_incomplete(exe):
            return {"state": "broken", "model": self.cfg.llm.model}
        return {"state": "sleeping", "model": self.cfg.llm.model}

    def overview(self, q) -> dict:
        _, edf, cats = self.load()
        if edf is None:
            raise ApiError("No transactions yet. Import a statement first.", 404)
        p = self.period(q.get("period"), edf)
        return dashboard.overview(self.cfg, edf, cats, p, load_imports(self.cfg), self.today())

    def transactions(self, q) -> dict:
        from . import explore

        _, edf, _ = self.load()
        if edf is None:
            return {"rows": [], "total": 0, "summary": explore.summarize(pd.DataFrame(columns=["debit", "credit", "date",
                                                                                                "txn_id", "counterparty"])),
                    "monthly": []}
        start, end = self.range_of(q, edf)

        def num(k):
            try:
                return float(q[k]) if q.get(k) not in (None, "") else None
            except ValueError:
                return None

        rows = explore.filter_transactions(
            edf, start=start, end=end, category=q.get("category", ""), payee=q.get("payee", ""),
            direction=q.get("dir", ""), q=q.get("q", ""), channel=q.get("channel", ""), account=q.get("account", ""),
            tag=q.get("tag", ""),
            min_amount=num("min"), max_amount=num("max"), sort=q.get("sort", "date_desc"))
        offset = int(q.get("offset", 0))
        limit = 100_000 if q.get("all") else min(int(q.get("limit", 100)), 500)
        page = rows.iloc[offset:offset + limit]
        filtered = any(q.get(k) for k in ("category", "payee", "dir", "q", "channel", "account", "tag", "min", "max"))
        return {
            "total": int(len(rows)),
            "money_in": round(float(rows["credit"].sum()), 2),
            "money_out": round(float(rows["debit"].sum()), 2),
            "summary": explore.summarize(rows),
            "monthly": explore.monthly_of(rows) if filtered and offset == 0 else [],
            "rows": [explore.row_dict(r) | {"ref_no": r.ref_no} for r in page.itertuples(index=False)],
        }

    # ------------------------------------------------------------- exploring
    def transaction(self, q) -> dict:
        from . import explore

        _, edf, _ = self.load()
        hit = edf[edf["txn_id"] == q.get("id", "")] if edf is not None else None
        if hit is None or hit.empty:
            raise ApiError("Transaction not found", 404)
        r = next(hit.itertuples(index=False))
        same_payee = edf[(edf["counterparty_key"] == r.counterparty_key) & (edf["txn_id"] != r.txn_id)] \
            if r.counterparty_key else edf.iloc[0:0]
        same_payee = same_payee.sort_values("date", ascending=False)
        mag = r.debit or r.credit
        size = edf["debit"].where(edf["debit"] > 0, edf["credit"])
        same_amount = edf[((size - mag).abs() < 0.005) & (edf["txn_id"] != r.txn_id)].sort_values("date", ascending=False)
        return explore.row_dict(r) | {
            "ref_no": r.ref_no, "source_file": r.source_file, "orig_name": display_name(r.orig_name),
            "day_seq": int(r.day_seq), "kind": r.kind,
            "payee_stats": {"count": int(len(same_payee)) + 1, "total_out": round(float(same_payee["debit"].sum() + r.debit), 2),
                            "median_out": round(float(same_payee["debit"][same_payee["debit"] > 0].median()), 2)
                            if (same_payee["debit"] > 0).any() else None},
            "same_payee": [explore.row_dict(x) for x in same_payee.head(6).itertuples(index=False)],
            "same_amount": [explore.row_dict(x) for x in same_amount.head(6).itertuples(index=False)],
        }

    def day(self, q) -> dict:
        from . import explore
        from .util import parse_date

        _, edf, _ = self.load()
        d = parse_date(q.get("date"))
        if edf is None or d is None:
            raise ApiError("Pick a date.")
        return explore.day_view(edf, d, int(q.get("around", 0)))

    def calendar(self, q) -> dict:
        from . import explore

        _, edf, _ = self.load()
        if edf is None:
            raise ApiError("Import a statement first.")
        month = q.get("month") or f"{an.last_day(edf):%Y-%m}"
        p = an.parse_period(month, self.today())
        out = explore.calendar_days(edf, p.start, p.end)
        out.update(month=f"{p.start:%Y-%m}", label=p.label, data_start=edf["date"].min())
        return out

    def upcoming(self, q) -> dict:
        from . import explore

        _, edf, _ = self.load()
        if edf is None:
            raise ApiError("Import a statement first.")
        return explore.upcoming(edf, int(q.get("days", 31)))

    def _dismissed_path(self) -> Path:
        return self.cfg.data_dir / "dismissed_alerts.csv"

    def alerts(self, q) -> dict:
        from . import explore
        from .util import read_csv_str

        _, edf, _ = self.load()
        if edf is None:
            return {"alerts": []}
        start, end = self.range_of(q, edf)
        start = start or date.fromisoformat(edf["date"].max()) - pd.Timedelta(days=90).to_pytimedelta()
        end = end or date.fromisoformat(edf["date"].max())
        p = self._dismissed_path()
        dismissed = set(read_csv_str(p)["id"]) if p.exists() else set()
        return {"alerts": explore.alerts(edf, start, end, dismissed)}

    def dismiss_alert(self, body: dict) -> dict:
        def apply():
            from .util import read_csv_str

            p = self._dismissed_path()
            df = read_csv_str(p) if p.exists() else pd.DataFrame(columns=["id"])
            df = pd.concat([df, pd.DataFrame([{"id": str(body.get("id", ""))[:20]}])], ignore_index=True).drop_duplicates()
            write_csv_atomic(df, p)

        self._changed("dismiss", apply)
        return {"ok": True}

    def people(self, _q) -> dict:
        from . import explore

        _, edf, _ = self.load()
        return {"people": explore.people_balances(edf) if edf is not None else []}

    def category_detail(self, q) -> dict:
        from . import explore

        _, edf, cats = self.load()
        name = q.get("name", "")
        if edf is None or name not in cats:
            raise ApiError("Category not found", 404)
        start, end = self.range_of(q, edf)
        c = cats[name]
        return {"name": name, "icon": c.icon, "kind": c.kind, "description": c.description,
                **explore.category_profile(edf, name, start, end)}

    def tags(self, _q) -> dict:
        from . import explore

        _, edf, _ = self.load()
        return {"tags": explore.tag_summary(edf) if edf is not None else []}

    def set_tags(self, body: dict) -> dict:
        from .categorize import clean_tags, load_annotations, save_annotations

        ids = [i for i in (body.get("ids") or []) if isinstance(i, str)]
        add, remove = clean_tags(body.get("add")), {t.lower() for t in clean_tags(body.get("remove"))}
        replace = body.get("set")
        if not ids:
            raise ApiError("Choose transactions first.")

        def apply():
            ann = load_annotations(self.cfg)
            rows = {r.txn_id: [r.txn_id, r.note, r.tags] for r in ann.itertuples(index=False)}
            for tid in ids:
                row = rows.setdefault(tid, [tid, "", ""])
                current = clean_tags(row[2].split(";")) if row[2] else []
                if replace is not None:
                    current = clean_tags(replace)
                current = [t for t in current if t.lower() not in remove]
                current += [t for t in add if t.lower() not in [c.lower() for c in current]]
                row[2] = ";".join(current)
            save_annotations(self.cfg, pd.DataFrame(list(rows.values()), columns=["txn_id", "note", "tags"]))

        self._changed("edit tags", apply)
        return {"ok": True, "updated": len(ids)}

    def search(self, q) -> dict:
        from . import explore

        _, edf, cats = self.load()
        if edf is None:
            return {"payees": [], "categories": [], "tags": [], "day": None, "transactions": []}
        return explore.search_all(edf, list(cats), q.get("q", ""))

    def _views_path(self) -> Path:
        return self.cfg.data_dir / "views.json"

    def views(self, _q) -> dict:
        p = self._views_path()
        return {"views": json.loads(p.read_text(encoding="utf-8")) if p.exists() else []}

    def save_view(self, body: dict) -> dict:
        name = (body.get("name") or "").strip()[:40]
        params = {k: str(v)[:200] for k, v in (body.get("params") or {}).items()
                  if k in ("q", "category", "payee", "dir", "period", "start", "end", "channel", "account", "tag",
                           "min", "max", "sort")}
        if not name:
            raise ApiError("Give the view a name.")
        with self.lock:
            views = [v for v in self.views({})["views"] if v["name"].lower() != name.lower()]
            views.append({"id": secrets.token_hex(4), "name": name, "params": params})
            self._views_path().write_text(json.dumps(views, indent=1), encoding="utf-8")
        return {"ok": True, "views": views}

    def delete_view(self, body: dict) -> dict:
        with self.lock:
            views = [v for v in self.views({})["views"] if v["id"] != body.get("id")]
            self._views_path().write_text(json.dumps(views, indent=1), encoding="utf-8")
        return {"ok": True, "views": views}

    def set_category(self, txn_id: str, body: dict) -> dict:
        _, _, cats = self.load()
        cat = body.get("category")
        if cat not in cats:
            raise ApiError(f"Unknown category {cat!r}")
        with self.lock:
            ledger = load_ledger(self.cfg)
            hit = ledger[ledger["txn_id"] == txn_id]
            if body.get("scope") != "payee":
                self._snapshot(f"set to {cat}")
            if hit.empty:
                raise ApiError("Transaction not found", 404)
            if body.get("scope") == "payee" and hit["counterparty_key"].iat[0]:
                return self.label_payee({"key": hit["counterparty_key"].iat[0], "category": cat})
            ov = load_overrides(self.cfg)
            ov = ov[ov["txn_id"] != txn_id]
            ov = pd.concat([ov, pd.DataFrame([{"txn_id": txn_id, "category": cat, "note": body.get("note", "")}])],
                           ignore_index=True)
            save_overrides(self.cfg, ov)
            self.recategorize(ledger)
        return {"ok": True, "updated": 1}

    def label_payee(self, body: dict) -> dict:
        _, _, cats = self.load()
        key, cat = body.get("key", ""), body.get("category")
        if cat not in cats or not key:
            raise ApiError("A payee and a valid category are required")
        with self.lock:
            self._snapshot(f"label payee as {cat}")
            ledger = load_ledger(self.cfg)
            rows = ledger[ledger["counterparty_key"] == key]
            if rows.empty:
                raise ApiError("Payee not found", 404)
            entry = {"key": key, "name": rows["counterparty"].mode().iat[0], "category": cat, "source": "user",
                     "confidence": "1.00", "example": rows["narration"].iat[0][:90]}
            save_merchants(self.cfg, upsert_merchants(load_merchants(self.cfg), [entry]))
            self.recategorize(ledger)
        return {"ok": True, "updated": int(len(rows))}

    def review(self, q) -> dict:
        ledger = load_ledger(self.cfg)
        if ledger.empty:
            return {"items": []}
        qd = review_queue(ledger, load_merchants(self.cfg), int(q.get("limit", 40)))
        items = []
        for r in qd.itertuples(index=False):
            sample = ledger[ledger["counterparty_key"] == r.counterparty_key].sort_values("date", ascending=False)
            items.append({
                "key": r.counterparty_key, "name": display_name(r.name), "category": r.category, "source": r.source,
                "count": int(r.n), "out": round(float(r.out_total), 2), "in": round(float(r.in_total), 2),
                "samples": [{"date": t.date, "narration": t.narration, "amount": round(t.credit - t.debit, 2)}
                            for t in sample.head(3).itertuples(index=False)],
            })
        return {"items": items}

    def upload(self, q, data: bytes) -> dict:
        name = Path(unquote(q.get("name", "statement"))).name
        if Path(name).suffix.lower() not in SUPPORTED_SUFFIXES:
            raise ApiError(f"{name}: only PDF, Excel (.xls/.xlsx) and CSV statements are supported")
        if len(data) > 50 * 1024 * 1024:
            raise ApiError(f"{name}: file is larger than 50 MB")
        self.cfg.inbox_dir.mkdir(parents=True, exist_ok=True)
        dest = self.cfg.inbox_dir / name
        n = 2
        while dest.exists():
            dest = self.cfg.inbox_dir / f"{Path(name).stem} ({n}){Path(name).suffix}"
            n += 1
        dest.write_bytes(data)
        return {"ok": True, "name": dest.name}

    def do_import(self, body: dict) -> dict:
        paths = inbox_files(self.cfg)
        if not paths:
            return {"files": [], "added": 0}
        results, _ = run_import(self.cfg, paths, password=body.get("password") or None, from_inbox=True)
        files = []
        for r in results:
            s = r.stmt
            files.append({
                "name": r.path.name, "status": r.status, "message": r.message, "warnings": r.warnings,
                "account": account_label(r.account), "added": r.added, "duplicates": r.duplicates,
                "rows": len(s.txns) if s else 0, "verified": bool(s.verified) if s else False,
                "checked_with": s.checked_with if s else "",
                "start": s.period_start.isoformat() if s else None, "end": s.period_end.isoformat() if s else None,
                "needs_password": r.status == "failed" and "password" in r.message.lower(),
            })
        return {"files": files, "added": sum(r.added for r in results)}

    def start_ai(self, body: dict) -> dict:
        with self.lock:
            if self.job.get("state") == "running":
                return self.job
            self.job = {"state": "running", "done": 0, "total": 0, "labelled": 0, "error": None}

        def work():
            try:
                res = run_ai_labelling(self.cfg, retry=bool(body.get("retry")),
                                       on_progress=lambda d, t: self.job.update(done=d, total=t))
                self.job.update(state="done", labelled=res["labelled"], total=res["total"], error=res["error"])
            except Exception as exc:  # noqa: BLE001 - report to the UI
                self.job.update(state="done", error=str(exc))

        threading.Thread(target=work, daemon=True).start()
        return self.job

    def ask(self, body: dict) -> dict:
        from .ask import Asker

        question = (body.get("question") or "").strip()
        if not question:
            raise ApiError("Type a question")
        _, edf, cats = self.load()
        if edf is None:
            raise ApiError("Import a statement first.")
        # One conversation (for follow-ups) and one query database, shared by every request thread, so
        # questions are answered one at a time. The local model couldn't run two at once anyway.
        with self._ask_lock:
            old, today = self._asker, self.today()
            # load() hands back a new frame whenever transactions or categories change
            if old is None or old.edf is not edf or old.today != today:
                client = Ollama(self.cfg.llm)
                client.ensure_ready()
                self._asker = Asker(client, edf, cats, today, self.cfg.report.fy_start_month,
                                    history=old.history if old else [])
                if old is not None:
                    old.conn.close()
            return self.answer_json(self._asker.ask(question))

    @staticmethod
    def answer_json(ans) -> dict:
        from .ask import display_frame

        table = display_frame(ans.result).head(50) if not ans.result.empty else pd.DataFrame()
        return {
            "text": ans.text, "mode": ans.mode, "sql": ans.sql,
            "understood": ans.spec.describe() if ans.spec is not None else None,
            "columns": [str(c).replace("change_pct", "Change") for c in table.columns],
            "rows": [[str(v) for v in row] for row in table.itertuples(index=False)]
            if len(table) * max(len(table.columns), 1) > 1 else [],
        }

    def report(self, body: dict) -> dict:
        from .printing import make_pdf

        _, edf, cats = self.load()
        if edf is None:
            raise ApiError("Import a statement first.")
        p = self.period(body.get("period"), edf)
        layout = body.get("layout") if body.get("layout") in ("phone", "a4") else self.cfg.report.layout
        path = make_pdf(self.cfg, edf, cats, p, load_imports(self.cfg), self.today(), layout=layout)
        return {"name": path.name, "url": "/reports/" + quote(path.name)}

    def reports(self, _q) -> dict:
        d = self.cfg.reports_dir
        files = sorted(d.glob("*.pdf"), key=lambda p: p.stat().st_mtime, reverse=True) if d.exists() else []
        return {"folder": str(d), "files": [{"name": p.name, "url": "/reports/" + quote(p.name), "size": p.stat().st_size,
                                             "modified": p.stat().st_mtime} for p in files]}

    def settings(self, _q) -> dict:
        budgets = an.load_budgets(self.cfg.budgets_csv)
        return {"self_names": self.cfg.self_names, "budgets": budgets, "data_dir": str(self.cfg.data_dir),
                "reports_dir": str(self.cfg.reports_dir), "model": self.cfg.llm.model}

    def save_settings(self, body: dict) -> dict:
        with self.lock:
            if "self_names" in body:
                names = [re.sub(r"[^A-Za-z .'-]", "", n).strip().upper() for n in body["self_names"]]
                names = [n for n in names if n]
                set_self_names(self.cfg.root / "config.toml", names)
                self.cfg = load_config(self.cfg.root)
            if "budgets" in body:
                _, _, cats = self.load()
                rows = []
                for cat, amount in (body["budgets"] or {}).items():
                    try:
                        v = float(amount)
                    except (TypeError, ValueError):
                        continue
                    if cat in cats and v > 0:
                        rows.append({"category": cat, "monthly_budget": f"{v:.0f}"})
                write_csv_atomic(pd.DataFrame(rows, columns=["category", "monthly_budget"]), self.cfg.budgets_csv)
            self.recategorize()
        return self.settings({})


    # ------------------------------------------------------------- undo
    def _label_files(self) -> list[Path]:
        d = self.cfg.data_dir
        return [self.cfg.categories_csv, self.cfg.rules_csv, self.cfg.merchants_csv, self.cfg.overrides_csv,
                self.cfg.budgets_csv, d / "payees.csv", d / "not_duplicates.csv", d / "annotations.csv",
                d / "dismissed_alerts.csv"]

    def _snapshot(self, label: str) -> None:
        self.undo_state = {"label": label,
                           "files": {p: (p.read_bytes() if p.exists() else None) for p in self._label_files()}}

    def _changed(self, label: str, fn, *args, **kwargs):
        """Run a change to the label files with an undo snapshot, then re-categorise."""
        from .catalog import CatalogError

        with self.lock:
            self._snapshot(label)
            try:
                result = fn(*args, **kwargs)
            except CatalogError as exc:
                self.undo_state = None
                raise ApiError(str(exc)) from exc
            ledger = self.recategorize()
        return result, ledger

    def undo(self, _body) -> dict:
        state = getattr(self, "undo_state", None)
        if not state:
            raise ApiError("Nothing to undo.")
        with self.lock:
            now = load_merchants(self.cfg)
            for p, data in state["files"].items():
                if data is None:
                    p.unlink(missing_ok=True)
                else:
                    p.write_bytes(data)
            # what the AI has labelled since then is not part of the change that you undo
            before = load_merchants(self.cfg)
            by_ai = now[(now["source"] == "llm") & ~now["key"].isin(before["key"])]
            if len(by_ai):
                save_merchants(self.cfg, pd.concat([before, by_ai], ignore_index=True))
            self.undo_state = None
            self.recategorize()
        return {"ok": True, "undone": state["label"]}

    # ------------------------------------------------------------- categories
    def categories(self, _q) -> dict:
        ledger, edf, cats = self.load()
        stats = {}
        if edf is not None:
            g = edf.groupby("category").agg(n=("txn_id", "count"), out=("debit", "sum"), inn=("credit", "sum"))
            stats = g.to_dict("index")
        from .categorize import PROTECTED

        return {"categories": [{"name": c.name, "kind": c.kind, "icon": c.icon, "description": c.description,
                                "protected": c.name in PROTECTED, "count": int(stats.get(c.name, {}).get("n", 0)),
                                "out": round(float(stats.get(c.name, {}).get("out", 0)), 2),
                                "in": round(float(stats.get(c.name, {}).get("inn", 0)), 2)} for c in cats.values()]}

    def create_category(self, body: dict) -> dict:
        from .catalog import create_category

        name, _ = self._changed(f"create {body.get('name')}", create_category, self.cfg, body.get("name", ""),
                                body.get("kind") or "expense", body.get("icon", ""), body.get("description", ""))
        return {"ok": True, "name": name}

    def update_category(self, body: dict) -> dict:
        from .catalog import update_category

        name, _ = self._changed(f"edit {body.get('name')}", update_category, self.cfg, body.get("name", ""),
                                body.get("new_name"), body.get("kind"), body.get("icon"), body.get("description"))
        return {"ok": True, "name": name}

    def delete_category(self, body: dict) -> dict:
        from .catalog import delete_category

        self._changed(f"delete {body.get('name')}", delete_category, self.cfg, body.get("name", ""),
                      body.get("move_to", ""))
        return {"ok": True}

    # ------------------------------------------------------------- payees
    def payees(self, q) -> dict:
        ledger = load_ledger(self.cfg)
        if ledger.empty:
            return {"payees": [], "total": 0}
        rows = ledger[ledger["counterparty_key"] != ""]
        if q.get("q"):
            s = q["q"].upper()
            hit = rows["orig_name"].str.contains(s, regex=False) | rows["counterparty"].str.contains(s, regex=False)
            rows = rows[rows["counterparty_key"].isin(set(rows.loc[hit, "counterparty_key"]))]
        g = rows.groupby("counterparty_key").agg(
            name=("counterparty", "first"), n=("txn_id", "count"), out=("debit", "sum"), inn=("credit", "sum"),
            category=("category", lambda s: s.mode().iat[0]), source=("category_source", lambda s: s.mode().iat[0]),
            variants=("orig_key", "nunique"), last=("date", "max"))
        g["weight"] = g["out"] + g["inn"]
        g = g.sort_values("weight" if q.get("sort") != "name" else "name", ascending=q.get("sort") == "name")
        total = len(g)
        g = g.head(int(q.get("limit", 200)))
        return {"total": total, "payees": [
            {"key": k, "name": display_name(r["name"]), "count": int(r["n"]), "out": round(float(r["out"]), 2),
             "in": round(float(r["inn"]), 2), "category": r["category"], "source": r["source"],
             "variants": int(r["variants"]), "last": r["last"]} for k, r in g.iterrows()]}

    def payee_detail(self, q) -> dict:
        ledger = load_ledger(self.cfg)
        rows = ledger[ledger["counterparty_key"] == q.get("key", "")]
        if rows.empty:
            raise ApiError("Payee not found", 404)
        variants = rows.groupby("orig_key").agg(name=("orig_name", "first"), n=("txn_id", "count")).reset_index()
        recent = rows.sort_values(["date", "day_seq"], ascending=False).head(40)
        from . import explore

        _, edf, _ = self.load()
        return {"key": q["key"], "name": display_name(rows["counterparty"].iat[0]), "profile": explore.payee_profile(edf, q["key"]),
                "category": rows["category"].mode().iat[0], "source": rows["category_source"].mode().iat[0],
                "count": int(len(rows)), "out": round(float(rows["debit"].sum()), 2),
                "in": round(float(rows["credit"].sum()), 2),
                "variants": [{"key": v.orig_key, "name": display_name(v.name), "count": int(v.n),
                              "merged": v.orig_key != q["key"]} for v in variants.itertuples(index=False)],
                "transactions": [{"id": r.txn_id, "date": r.date, "narration": r.narration,
                                  "amount": round(r.credit - r.debit, 2), "category": r.category}
                                 for r in recent.itertuples(index=False)]}

    def rename_payee(self, body: dict) -> dict:
        from .catalog import rename_payee

        self._changed("rename payee", rename_payee, self.cfg, body.get("key", ""), body.get("name", ""))
        return {"ok": True}

    def merge_payees(self, body: dict) -> dict:
        from .catalog import merge_payees

        keys = body.get("keys") or []
        into = body.get("into") or (keys[0] if keys else "")
        _, ledger = self._changed(f"merge {len(keys)} payees", merge_payees, self.cfg, keys, into, body.get("name"))
        return {"ok": True, "into": into, "count": int((ledger["counterparty_key"] == into).sum())}

    def unmerge_payee(self, body: dict) -> dict:
        from .catalog import unmerge_payee

        self._changed("unmerge payee", unmerge_payee, self.cfg, body.get("key", ""))
        return {"ok": True}

    def duplicates(self, _q) -> dict:
        from .catalog import duplicate_suggestions

        return {"groups": duplicate_suggestions(load_ledger(self.cfg), self.cfg)}

    def not_duplicates(self, body: dict) -> dict:
        from .catalog import ignore_duplicates

        self._changed("mark not the same", ignore_duplicates, self.cfg, body.get("keys") or [])
        return {"ok": True}

    # ------------------------------------------------------------- transactions in bulk, notes
    def bulk_category(self, body: dict) -> dict:
        _, _, cats = self.load()
        cat, ids = body.get("category"), set(body.get("ids") or [])
        if cat not in cats or not ids:
            raise ApiError("Choose transactions and a category.")

        def apply():
            ledger = load_ledger(self.cfg)
            sel = ledger[ledger["txn_id"].isin(ids)]
            if body.get("scope") == "payee":
                keys = [k for k in sel["counterparty_key"].unique() if k]
                m = load_merchants(self.cfg)
                entries = [{"key": k, "name": sel.loc[sel["counterparty_key"] == k, "counterparty"].iat[0],
                            "category": cat, "source": "user", "confidence": "1.00", "example": ""} for k in keys]
                save_merchants(self.cfg, upsert_merchants(m, entries))
                rest = sel[sel["counterparty_key"] == ""]["txn_id"]
            else:
                rest = sel["txn_id"]
            ov = load_overrides(self.cfg)
            keep_notes = dict(zip(ov["txn_id"], ov["note"]))
            ov = ov[~ov["txn_id"].isin(set(rest))]
            new = pd.DataFrame([{"txn_id": t, "category": cat, "note": keep_notes.get(t, "")} for t in rest])
            save_overrides(self.cfg, pd.concat([ov, new], ignore_index=True) if len(new) else ov)

        _, ledger = self._changed(f"set {len(ids)} to {cat}", apply)
        return {"ok": True, "updated": int(len(ids))}

    def set_note(self, txn_id: str, body: dict) -> dict:
        """Notes live in annotations.csv, so adding one never pins the transaction's category."""
        from .categorize import load_annotations, save_annotations

        def apply():
            ann = load_annotations(self.cfg)
            note = (body.get("note") or "").strip()[:200]
            if (ann["txn_id"] == txn_id).any():
                ann.loc[ann["txn_id"] == txn_id, "note"] = note
            else:
                ann = pd.concat([ann, pd.DataFrame([{"txn_id": txn_id, "note": note, "tags": ""}])], ignore_index=True)
            save_annotations(self.cfg, ann)
            ov = load_overrides(self.cfg)  # notes saved by older versions sat on overrides; clear those copies
            if (ov["txn_id"] == txn_id).any():
                ov.loc[ov["txn_id"] == txn_id, "note"] = ""
                save_overrides(self.cfg, ov)

        self._changed("edit note", apply)
        return {"ok": True}

    # ------------------------------------------------------------- rules
    def rules(self, _q) -> dict:
        from .catalog import list_rules

        return {"rules": list_rules(self.cfg)}

    def add_rule(self, body: dict) -> dict:
        from .catalog import add_text_rule

        _, ledger = self._changed("add rule", add_text_rule, self.cfg, body.get("text", ""), body.get("category", ""),
                                  body.get("direction", "any"))
        text = (body.get("text") or "").upper()
        return {"ok": True, "matches": int(ledger["narration"].str.upper().str.contains(text, regex=False).sum())}

    def delete_rule(self, body: dict) -> dict:
        from .catalog import delete_rule

        self._changed("delete rule", delete_rule, self.cfg, int(body.get("index", -1)))
        return {"ok": True}


def set_self_names(config_path: Path, names: list[str]) -> None:
    """Rewrite only the self_names line of config.toml, keeping the user's comments."""
    text = config_path.read_bytes().decode("utf-8-sig").replace("\r\n", "\n") if config_path.exists() else ""
    line = "self_names = [" + ", ".join(json.dumps(n) for n in names) + "]"
    if re.search(r"(?m)^self_names\s*=.*$", text):
        text = re.sub(r"(?m)^self_names\s*=.*$", lambda _m: line, text, count=1)
    elif "[owner]" in text:
        text = text.replace("[owner]", "[owner]\n" + line, 1)
    else:
        text += f"\n[owner]\n{line}\n"
    config_path.write_text(text, encoding="utf-8")


# --------------------------------------------------------------------------- HTTP plumbing

ROUTES = [
    ("GET", r"/api/meta", "meta"), ("GET", r"/api/overview", "overview"),
    ("GET", r"/api/transactions", "transactions"), ("GET", r"/api/review", "review"),
    ("GET", r"/api/reports", "reports"), ("GET", r"/api/settings", "settings"),
    ("POST", r"/api/settings", "save_settings"), ("POST", r"/api/payees/label", "label_payee"),
    ("POST", r"/api/import", "do_import"), ("POST", r"/api/ai/start", "start_ai"),
    ("POST", r"/api/ask", "ask"), ("POST", r"/api/report", "report"),
    ("GET", r"/api/categories", "categories"), ("POST", r"/api/categories/create", "create_category"),
    ("POST", r"/api/categories/update", "update_category"), ("POST", r"/api/categories/delete", "delete_category"),
    ("GET", r"/api/payees", "payees"), ("GET", r"/api/payees/detail", "payee_detail"),
    ("POST", r"/api/payees/rename", "rename_payee"), ("POST", r"/api/payees/merge", "merge_payees"),
    ("POST", r"/api/payees/unmerge", "unmerge_payee"), ("GET", r"/api/payees/duplicates", "duplicates"),
    ("POST", r"/api/payees/not-duplicates", "not_duplicates"), ("POST", r"/api/transactions/bulk", "bulk_category"),
    ("GET", r"/api/rules", "rules"), ("POST", r"/api/rules", "add_rule"), ("POST", r"/api/rules/delete", "delete_rule"),
    ("POST", r"/api/undo", "undo"),
    ("GET", r"/api/transaction", "transaction"), ("GET", r"/api/day", "day"), ("GET", r"/api/calendar", "calendar"),
    ("GET", r"/api/upcoming", "upcoming"), ("GET", r"/api/alerts", "alerts"), ("POST", r"/api/alerts/dismiss", "dismiss_alert"),
    ("GET", r"/api/people", "people"), ("GET", r"/api/category", "category_detail"), ("GET", r"/api/tags", "tags"),
    ("POST", r"/api/tags", "set_tags"), ("GET", r"/api/search", "search"), ("GET", r"/api/views", "views"),
    ("POST", r"/api/views", "save_view"), ("POST", r"/api/views/delete", "delete_view"),
]


def make_handler(app: App, allowed_hosts: set[str]):
    class Handler(BaseHTTPRequestHandler):
        server_version = f"fintrack/{__version__}"

        def log_message(self, fmt, *args):  # quiet console
            pass

        # ---- helpers
        def _send(self, status: int, body: bytes, ctype: str, extra: dict | None = None):
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy",
                             "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
                             "script-src 'self'; connect-src 'self'; frame-ancestors 'none'")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _json(self, obj, status: int = 200):
            self._send(status, json.dumps(obj, default=str).encode("utf-8"), "application/json; charset=utf-8")

        def _host_ok(self) -> bool:
            return (self.headers.get("Host") or "").lower() in allowed_hosts

        def _token_ok(self, query: dict) -> bool:
            sent = self.headers.get("X-Fin-Token") or query.get("t")
            if not sent:
                c = SimpleCookie(self.headers.get("Cookie") or "")
                sent = c["fin_t"].value if "fin_t" in c else None
            return bool(sent) and secrets.compare_digest(sent, app.token)

        def _read_body(self) -> bytes:
            n = int(self.headers.get("Content-Length") or 0)
            if n > 60 * 1024 * 1024:
                raise ApiError("Request too large", 413)
            return self.rfile.read(n) if n else b""

        # ---- dispatch
        def do_GET(self):
            self._handle("GET")

        def do_POST(self):
            self._handle("POST")

        def _handle(self, method: str):
            url = urlparse(self.path)
            query = {k: v[-1] for k, v in parse_qs(url.query).items()}
            path = url.path
            if not self._host_ok():
                return self._send(403, b"Forbidden host", "text/plain")
            try:
                if method == "GET" and path in ("/", "/index.html"):
                    return self._index(query)
                if method == "GET" and path.startswith("/static/"):
                    return self._static(path[len("/static/"):])
                if not self._token_ok(query):
                    return self._json({"error": "Not authorised - open the link printed by 'fin ui'."}, 401)
                if method == "GET" and path.startswith("/reports/"):
                    return self._report_file(unquote(path[len("/reports/"):]))
                m = re.fullmatch(r"/api/transactions/([0-9a-f]{6,32})/category", path)
                if method == "POST" and m:
                    return self._json(app.set_category(m.group(1), json.loads(self._read_body() or b"{}")))
                m = re.fullmatch(r"/api/transactions/([0-9a-f]{6,32})/note", path)
                if method == "POST" and m:
                    return self._json(app.set_note(m.group(1), json.loads(self._read_body() or b"{}")))
                if method == "POST" and path == "/api/upload":
                    return self._json(app.upload(query, self._read_body()))
                if method == "GET" and path == "/api/ai/status":
                    return self._json(app.job)
                for verb, pattern, name in ROUTES:
                    if verb == method and re.fullmatch(pattern, path):
                        arg = query if method == "GET" else json.loads(self._read_body() or b"{}")
                        return self._json(getattr(app, name)(arg))
                return self._json({"error": "Not found"}, 404)
            except ApiError as exc:
                return self._json({"error": str(exc)}, exc.status)
            except (ValueError, LLMError, PrintError, FileLockedError) as exc:
                return self._json({"error": str(exc)}, 400)
            except ConnectionError:
                pass  # you opened another page before this reply was complete
            except Exception as exc:  # noqa: BLE001
                traceback.print_exc()
                return self._json({"error": f"Unexpected error: {exc}"}, 500)

        def _index(self, query: dict):
            local = self.client_address[0] in ("127.0.0.1", "::1")
            if not local and not self._token_ok(query):
                return self._send(401, b"Open the full link shown by 'fin ui --phone' (it contains a key).",
                                  "text/plain; charset=utf-8")
            html = (WEB / "index.html").read_text(encoding="utf-8").replace("__FIN_TOKEN__", app.token)
            cookie = f"fin_t={app.token}; Path=/; HttpOnly; SameSite=Strict"
            self._send(200, html.encode("utf-8"), "text/html; charset=utf-8", {"Set-Cookie": cookie})

        def _static(self, name: str):
            p = (WEB / name).resolve()
            if WEB.resolve() not in p.parents or not p.is_file():
                return self._send(404, b"Not found", "text/plain")
            ctype = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
            if ctype.startswith("text/") or p.suffix in (".js", ".css", ".svg"):
                ctype = {".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml"}.get(p.suffix, ctype)
                ctype += "; charset=utf-8"
            self._send(200, p.read_bytes(), ctype)

        def _report_file(self, name: str):
            p = (app.cfg.reports_dir / Path(name).name)
            if not p.is_file() or p.suffix.lower() != ".pdf":
                return self._json({"error": "Report not found"}, 404)
            disp = f'inline; filename="{p.name}"'
            self._send(200, p.read_bytes(), "application/pdf", {"Content-Disposition": disp})

    return Handler


def lan_ip() -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))  # no packet is sent; picks the LAN interface
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def serve(cfg: Config, port: int = 8765, phone: bool = False, open_browser: bool = True, console=None) -> None:
    app = App(cfg)
    host = "0.0.0.0" if phone else "127.0.0.1"
    for candidate in range(port, port + 20):
        try:
            httpd = ThreadingHTTPServer((host, candidate), None)
            port = candidate
            break
        except OSError:
            continue
    else:
        raise RuntimeError("No free port found for the web UI.")
    allowed = {f"127.0.0.1:{port}", f"localhost:{port}"}
    ip = lan_ip()
    if phone:
        allowed.add(f"{ip}:{port}")
    httpd.RequestHandlerClass = make_handler(app, allowed)
    local_url = f"http://127.0.0.1:{port}/"
    say = console.print if console else print
    say(f"fintrack is running at {local_url}  (Ctrl+C to stop)")
    if phone:
        say(f"On your phone (same Wi-Fi), open:  http://{ip}:{port}/?t={app.token}")
        say("Keep this link private - anyone on your Wi-Fi with it can see your data. Stop with Ctrl+C.")
    if open_browser:
        threading.Timer(0.6, lambda: webbrowser.open(local_url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
