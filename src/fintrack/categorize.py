"""Assign a category to every transaction.

Precedence - the first source that has an answer wins:
  1. overrides.csv     your correction for one specific transaction
  2. merchants.csv     merchant labels YOU set (source=user), e.g. your landlord -> Rent & Home
  3. [owner] names     transfers to/from your own name -> Self Transfer
  4. rules.csv         ordered regex rules (ships with patterns for common Indian merchants). A few fixed texts
                       of the banks, which those patterns would get wrong, come before them but after your rules
  5. channel           cash from an ATM, bank charges and interest that no rule knows. On a credit card, payments of
                       the bill and charges come before the shipped patterns
  6. merchants.csv     labels suggested by the local LLM (source=llm), asked once per merchant
  7. person heuristic  'FIRSTNAME SURNAME' via UPI/IMPS/NEFT -> People
  8. Uncategorized

A credit-card bill that you paid from one of your accounts becomes a Self Transfer if the card's statement shows the
same payment: the purchases on the card are the spending. See _match_card_bills().

Because the LLM's answers are cached per merchant, categorisation is deterministic and
re-running it never re-asks the model about a merchant it has already labelled.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from typing import Callable

import pandas as pd

from .config import Config
from .defaults import (
    BANK_RULES,
    CARD_CATEGORIES,
    CHANNEL_CATEGORIES,
    DEFAULT_CATEGORIES,
    DEFAULT_ICONS,
    DEFAULT_RULES,
)
from .locking import data_lock
from .narration import looks_like_person
from .util import RUPEE, fmt_inr, is_card, norm_space, now_iso, read_csv_str, write_csv_atomic

KINDS = ("income", "expense", "investment", "transfer", "auto")
UNCATEGORIZED = "Uncategorized"
PEOPLE = "People"
SELF_TRANSFER = "Self Transfer"
CARD_BILL = "Credit Card Bill"

CATEGORY_COLUMNS = ["category", "kind", "description", "icon"]
PAYEE_COLUMNS = ["key", "merged_into", "display_name"]
PROTECTED = {"Uncategorized", "People", "Self Transfer"}  # the engine refers to these by name
RULE_COLUMNS = ["pattern", "category", "direction", "min_amount", "max_amount", "note"]
MERCHANT_COLUMNS = ["key", "name", "category", "source", "confidence", "updated", "example"]
OVERRIDE_COLUMNS = ["txn_id", "category", "note"]
ANNOTATION_COLUMNS = ["txn_id", "note", "tags"]  # notes and tags never affect the category
_P2P_CHANNELS = {"UPI", "IMPS", "NEFT", "RTGS", "TRANSFER"}
# company markers are stripped from display names, so check the raw narration for them
_COMPANY = re.compile(r"\b(PVT|PRIVATE|LTD|LIMITED|LLP|INC|CORP|CORPORATION)\b")


@dataclass(frozen=True)
class Category:
    name: str
    kind: str
    description: str
    icon: str = ""


@dataclass
class Rule:
    regex: re.Pattern
    category: str
    direction: str
    min_amount: float | None
    max_amount: float | None
    shipped: bool  # one of fintrack's own, not yours

    def matches(self, text: str, amount: float) -> bool:
        if self.direction == "debit" and amount >= 0 or self.direction == "credit" and amount <= 0:
            return False
        if self.min_amount is not None and abs(amount) < self.min_amount:
            return False
        if self.max_amount is not None and abs(amount) > self.max_amount:
            return False
        return self.regex.search(text) is not None


# --------------------------------------------------------------------------- files

def default_categories_frame() -> pd.DataFrame:
    return pd.DataFrame([(n, k, d, DEFAULT_ICONS.get(n, "")) for n, k, d in DEFAULT_CATEGORIES], columns=CATEGORY_COLUMNS)


def default_rules_frame() -> pd.DataFrame:
    return pd.DataFrame(
        [(p, c, d, "", "", n) for p, c, d, n in DEFAULT_RULES], columns=RULE_COLUMNS
    )


def _read(path, columns: list[str]) -> pd.DataFrame:
    if not path.exists():
        return pd.DataFrame({c: pd.Series(dtype="str") for c in columns})
    df = read_csv_str(path)
    for c in columns:
        if c not in df.columns:
            df[c] = ""
    return df[columns]


def load_categories(cfg: Config) -> tuple[dict[str, Category], list[str]]:
    df = _read(cfg.categories_csv, CATEGORY_COLUMNS) if cfg.categories_csv.exists() else default_categories_frame()
    cats: dict[str, Category] = {}
    warnings: list[str] = []
    for r in df.itertuples(index=False):
        name = norm_space(r.category)
        if not name:
            continue
        kind = norm_space(r.kind).lower() or "expense"
        if kind not in KINDS:
            warnings.append(f"categories.csv: '{name}' has unknown kind '{kind}' - using 'expense'.")
            kind = "expense"
        icon = norm_space(r.icon) or DEFAULT_ICONS.get(name, "")
        cats[name] = Category(name, kind, norm_space(r.description), icon)
    for name, kind, desc in DEFAULT_CATEGORIES:  # the engine relies on these three
        if name in PROTECTED and name not in cats:
            cats[name] = Category(name, kind, desc, DEFAULT_ICONS.get(name, ""))
    return cats, warnings


def load_rules(cfg: Config, cats: dict[str, Category]) -> tuple[list[Rule], list[str]]:
    df = _read(cfg.rules_csv, RULE_COLUMNS) if cfg.rules_csv.exists() else default_rules_frame()
    rules: list[Rule] = []
    warnings: list[str] = []
    shipped = {p for p, *_ in DEFAULT_RULES}
    for i, r in enumerate(df.itertuples(index=False), start=2):  # line 1 is the header
        pattern = str(r.pattern).strip()
        if not pattern or pattern.startswith("#"):
            continue
        category = norm_space(r.category)
        if category not in cats:
            warnings.append(f"rules.csv line {i}: unknown category '{category}' - rule ignored.")
            continue
        try:
            rx = re.compile(pattern, re.I)
        except re.error as exc:
            warnings.append(f"rules.csv line {i}: bad pattern ({exc}) - rule ignored.")
            continue
        direction = norm_space(r.direction).lower() or "any"
        if direction not in ("any", "debit", "credit"):
            direction = "any"

        def num(v):
            try:
                return float(v) if str(v).strip() else None
            except ValueError:
                return None

        rules.append(Rule(rx, category, direction, num(r.min_amount), num(r.max_amount), pattern in shipped))
    return rules, warnings


def load_payees(cfg: Config) -> pd.DataFrame:
    return _read(cfg.data_dir / "payees.csv", PAYEE_COLUMNS)


def save_payees(cfg: Config, df: pd.DataFrame) -> None:
    keep = df[(df["merged_into"] != "") | (df["display_name"] != "")]
    write_csv_atomic(keep[PAYEE_COLUMNS], cfg.data_dir / "payees.csv")


def load_payee_map(cfg: Config) -> tuple[dict[str, str], dict[str, str]]:
    """-> (aliases: original key -> final merged key, names: key -> chosen display name)."""
    df = load_payees(cfg)
    parent = {r.key: r.merged_into for r in df.itertuples(index=False) if r.key and r.merged_into and r.key != r.merged_into}
    aliases = {}
    for k in parent:
        seen, cur = {k}, k
        while cur in parent and parent[cur] not in seen:  # follow chains, guard against cycles
            cur = parent[cur]
            seen.add(cur)
        aliases[k] = cur
    names = {r.key: r.display_name for r in df.itertuples(index=False) if r.key and r.display_name}
    return aliases, names


def load_annotations(cfg: Config) -> pd.DataFrame:
    return _read(cfg.data_dir / "annotations.csv", ANNOTATION_COLUMNS)


def save_annotations(cfg: Config, df: pd.DataFrame) -> None:
    keep = df[(df["note"] != "") | (df["tags"] != "")]
    write_csv_atomic(keep[ANNOTATION_COLUMNS], cfg.data_dir / "annotations.csv")


def clean_tags(tags) -> list[str]:
    out = []
    for t in tags or []:
        t = norm_space(str(t).replace(";", " ").lstrip("#"))[:30]
        if t and t.lower() not in [x.lower() for x in out]:
            out.append(t)
    return out


def load_merchants(cfg: Config) -> pd.DataFrame:
    return _read(cfg.merchants_csv, MERCHANT_COLUMNS)


def save_merchants(cfg: Config, df: pd.DataFrame) -> None:
    write_csv_atomic(df[MERCHANT_COLUMNS].sort_values(["source", "name"], kind="stable"), cfg.merchants_csv)


def upsert_merchants(df: pd.DataFrame, entries: list[dict]) -> pd.DataFrame:
    """Insert or replace merchant labels by key. A user label is never overwritten by the LLM."""
    rows = {r["key"]: dict(r) for r in df.to_dict("records")}
    for e in entries:
        key = e["key"]
        if not key:
            continue
        if rows.get(key, {}).get("source") == "user" and e.get("source") != "user":
            continue
        rows[key] = {c: str(e.get(c, rows.get(key, {}).get(c, ""))) for c in MERCHANT_COLUMNS}
        rows[key]["updated"] = now_iso()
    return pd.DataFrame(list(rows.values()), columns=MERCHANT_COLUMNS) if rows else df


def load_overrides(cfg: Config) -> pd.DataFrame:
    return _read(cfg.overrides_csv, OVERRIDE_COLUMNS)


def save_overrides(cfg: Config, df: pd.DataFrame) -> None:
    write_csv_atomic(df[OVERRIDE_COLUMNS], cfg.overrides_csv)


# --------------------------------------------------------------------------- engine

@dataclass
class Categorizer:
    cats: dict[str, Category]
    rules: list[Rule]
    user_map: dict[str, str]
    llm_map: dict[str, str]
    overrides: dict[str, tuple[str, str]]
    self_tokens: list[set[str]]
    aliases: dict[str, str] = field(default_factory=dict)  # original payee key -> merged payee key
    names: dict[str, str] = field(default_factory=dict)  # payee key -> display name you chose
    notes: dict[str, tuple[str, str]] = field(default_factory=dict)  # txn_id -> (note, tags)
    bank_rules: list[Rule] = field(default_factory=list)  # see defaults.BANK_RULES

    @classmethod
    def from_config(cls, cfg: Config) -> tuple["Categorizer", list[str]]:
        cats, w1 = load_categories(cfg)
        rules, w2 = load_rules(cfg, cats)
        bank_rules = [Rule(re.compile(p, re.I), c, d, None, None, True) for p, c, d in BANK_RULES if c in cats]
        merchants = load_merchants(cfg)
        user_map, llm_map = {}, {}
        for r in merchants.itertuples(index=False):
            if r.category not in cats:
                continue
            (user_map if r.source == "user" else llm_map)[r.key] = r.category
        overrides = {}
        for r in load_overrides(cfg).itertuples(index=False):
            if r.txn_id and r.category in cats:
                overrides[r.txn_id] = (r.category, r.note)
        self_tokens = [set(n.upper().split()) for n in cfg.self_names if n.strip()]
        aliases, names = load_payee_map(cfg)
        notes = {r.txn_id: (r.note, r.tags) for r in load_annotations(cfg).itertuples(index=False) if r.txn_id}
        return cls(cats, rules, user_map, llm_map, overrides, self_tokens, aliases, names, notes, bank_rules), w1 + w2

    def _rule(self, narration: str, amount: float) -> Rule | None:
        text = narration.upper()
        rule = next((r for r in self.rules if r.matches(text, amount)), None)
        if rule is None or rule.shipped:
            rule = next((r for r in self.bank_rules if r.matches(text, amount)), rule)
        return rule

    def classify(self, txn_id: str, narration: str, counterparty: str, key: str, channel: str,
                 amount: float, account: str = "") -> tuple[str, str, str]:
        """-> (category, source, note)"""
        flow = (channel, "debit" if amount < 0 else "credit")
        if txn_id in self.overrides:
            cat, note = self.overrides[txn_id]
            return cat, "override", note
        if key and key in self.user_map:
            return self.user_map[key], "user", ""
        if self.self_tokens and counterparty:
            words = set(counterparty.upper().split())
            if any(tokens <= words for tokens in self.self_tokens):
                return SELF_TRANSFER, "owner", ""
        rule = self._rule(narration, amount)
        if is_card(account) and (rule is None or rule.shipped) and CARD_CATEGORIES.get(flow) in self.cats:
            return CARD_CATEGORIES[flow], "rule", ""
        if rule is not None:
            return rule.category, "rule", ""
        by_channel = CHANNEL_CATEGORIES.get(flow)
        if by_channel in self.cats:
            return by_channel, "rule", ""
        if key and key in self.llm_map:
            return self.llm_map[key], "llm", ""
        if channel in _P2P_CHANNELS and looks_like_person(counterparty) and not _COMPANY.search(narration.upper()):
            return PEOPLE, "heuristic", ""
        return UNCATEGORIZED, "none", ""

    def apply(self, df: pd.DataFrame) -> pd.DataFrame:
        if df.empty:
            return df
        out = df.copy()
        # resolve merged payees first, so labels and analytics see one payee per person/merchant
        keys = [self.aliases.get(k, k) for k in out["orig_key"]]
        first_name = dict(zip(out["orig_key"][::-1], out["orig_name"][::-1]))  # any original spelling
        out["counterparty_key"] = keys
        out["counterparty"] = [self.names.get(k) or first_name.get(k) or n for k, n in zip(keys, out["orig_name"])]
        results = [
            self.classify(r.txn_id, r.narration, r.counterparty, r.counterparty_key, r.channel,
                          r.credit - r.debit, r.account)
            for r in out.itertuples(index=False)
        ]
        out["category"] = [c for c, _, _ in results]
        out["category_source"] = [s for _, s, _ in results]
        if SELF_TRANSFER in self.cats:
            _match_card_bills(out)
        out["note"] = [self.notes[t][0] if t in self.notes and self.notes[t][0] else n
                       for t, (_, _, n) in zip(out["txn_id"], results)]
        out["tags"] = [self.notes[t][1] if t in self.notes else "" for t in out["txn_id"]]
        return out


def _match_card_bills(out: pd.DataFrame) -> None:
    """Turn a card bill into a Self Transfer if the card shows a payment of the same amount within a week. Without the
    card's statement it stays a Credit Card Bill, so nothing is counted twice and nothing is lost."""
    on_card = out["account"].map(is_card)
    bills = out[~on_card & (out["debit"] > 0) & (out["category"] == CARD_BILL) & (out["category_source"] != "override")]
    payments = out[on_card & (out["credit"] > 0) & (out["category"] == SELF_TRANSFER)].sort_values("date")
    if bills.empty or payments.empty:
        return
    waiting: dict[int, list[tuple[date, str, int]]] = {}  # paise -> (day, the card if the bill names one, row)
    for i, r in zip(bills.index, bills.itertuples(index=False)):
        named = re.fullmatch(r"CREDIT CARD (\d{4})", r.orig_name)
        waiting.setdefault(round(r.debit * 100), []).append((date.fromisoformat(r.date), named.group(1) if named else "", i))
    for r in payments.itertuples(index=False):
        day, last4 = date.fromisoformat(r.date), r.account.rpartition("-")[2]
        same = waiting.get(round(r.credit * 100), [])
        near = [(card != last4, abs((day - d).days), i, (d, card, i)) for d, card, i in same
                if (not card or card == last4 or not last4.isdigit()) and abs((day - d).days) <= 7]
        if near:
            *_, i, entry = min(near)
            same.remove(entry)
            out.loc[i, ["category", "category_source"]] = [SELF_TRANSFER, "rule"]


def categorize_ledger(cfg: Config, df: pd.DataFrame) -> tuple[pd.DataFrame, list[str]]:
    engine, warnings = Categorizer.from_config(cfg)
    return engine.apply(df), warnings


def recategorize(cfg: Config, ledger: pd.DataFrame | None = None) -> tuple[pd.DataFrame, list[str]]:
    """Apply the rules and labels to every transaction and save the result.
    ledger: only if you have loaded it in the same data_lock()."""
    from .ledger import load_ledger, save_ledger

    with data_lock(cfg):
        ledger, warnings = categorize_ledger(cfg, load_ledger(cfg) if ledger is None else ledger)
        save_ledger(cfg, ledger)
    return ledger, warnings


# --------------------------------------------------------------------------- LLM assist

def llm_queue(df: pd.DataFrame, merchants: pd.DataFrame, retry: bool = False) -> pd.DataFrame:
    """Merchants the rules could not place and the LLM has not been asked about yet."""
    asked = set(merchants["key"]) if not retry else set(merchants.loc[merchants["source"] == "user", "key"])
    pending = df[df["category_source"].isin(["heuristic", "none", "llm" if retry else "-"])
                 & (df["counterparty_key"] != "") & ~df["counterparty_key"].isin(asked)]
    if pending.empty:
        return pd.DataFrame(columns=["key", "name", "channel", "n_out", "n_in", "out_total", "in_total", "example"])
    rows = []
    for key, g in pending.groupby("counterparty_key", sort=False):
        rows.append({
            "key": key,
            "name": g["counterparty"].mode().iat[0],
            "channel": g["channel"].mode().iat[0],
            "n_out": int((g["debit"] > 0).sum()),
            "n_in": int((g["credit"] > 0).sum()),
            "out_total": float(g["debit"].sum()),
            "in_total": float(g["credit"].sum()),
            "example": g["narration"].iat[0][:90],
        })
    q = pd.DataFrame(rows)
    q["weight"] = q["out_total"] + q["in_total"]
    return q.sort_values("weight", ascending=False).drop(columns="weight").reset_index(drop=True)


_SYSTEM = """You label bank-statement counterparties for an Indian personal-finance app.
For each numbered counterparty choose exactly one category from the allowed list.
Rules:
- "People" is only for a human's name, like "RAHUL SHARMA", "PRIYA K" or "MANJUNATHA S".
- A brand or shop name is a business even when it is made of ordinary words. Choose by what it sells.
- If the name does not reveal what is sold (e.g. "SHREE BALAJI ENTERPRISES", "XYZ TRADERS"), answer
  "Uncategorized".
- confidence is how sure you are: 1.0 famous brand you recognise, 0.5 plausible guess, 0.2 no real idea.
Answer with JSON only: {"results": [{"id": 1, "category": "...", "confidence": 0.5}, ...]}"""


def _flow_text(r) -> str:
    parts = []
    if r.n_out:
        parts.append(f"paid {r.n_out}x total {fmt_inr(r.out_total, symbol='Rs ')}")
    if r.n_in:
        parts.append(f"received {r.n_in}x total {fmt_inr(r.in_total, symbol='Rs ')}")
    return ", ".join(parts)


def suggest_with_llm(client, cats: dict[str, Category], queue: pd.DataFrame, batch_size: int,
                     on_batch: Callable[[list[dict], int, int], None] | None = None) -> list[dict]:
    """Ask the local model to label merchants in small batches. Returns merchant rows.

    on_batch(entries, done, total) runs after every batch so callers can save progress."""
    allowed = [c for c in cats if c != SELF_TRANSFER]
    cat_lines = "\n".join(f"- {c.name}: {c.description}" for c in cats.values() if c.name in allowed)
    schema = {
        "type": "object",
        "properties": {
            "results": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "integer"},
                        "category": {"type": "string", "enum": allowed},
                        "confidence": {"type": "number"},
                    },
                    "required": ["id", "category", "confidence"],
                },
            }
        },
        "required": ["results"],
    }
    out: list[dict] = []
    total = len(queue)
    for start in range(0, total, batch_size):
        batch = queue.iloc[start:start + batch_size]
        lines = [f"{i}. {r.name} | via {r.channel} | {_flow_text(r)} | e.g. \"{r.example}\""
                 for i, r in enumerate(batch.itertuples(index=False), start=1)]
        user = f"Allowed categories:\n{cat_lines}\n\nCounterparties:\n" + "\n".join(lines)
        data = client.chat_json(_SYSTEM, user, schema, max_tokens=60 * len(batch) + 100)
        by_id = {}
        for item in data.get("results", []) if isinstance(data, dict) else []:
            try:
                by_id[int(item.get("id"))] = item
            except (TypeError, ValueError):
                continue
        entries = []
        for i, r in enumerate(batch.itertuples(index=False), start=1):
            item = by_id.get(i)
            if not item or item.get("category") not in cats:
                continue
            try:
                conf = max(0.0, min(1.0, float(item.get("confidence", 0.5))))
            except (TypeError, ValueError):
                conf = 0.5
            entries.append({"key": r.key, "name": r.name, "category": item["category"], "source": "llm",
                            "confidence": f"{conf:.2f}", "example": r.example})
        out.extend(entries)
        if on_batch:
            on_batch(entries, min(start + batch_size, total), total)
    return out


def save_ai_labels(cfg: Config, entries: list[dict]) -> None:
    """Add the model's labels to the files as they are now: while it was thinking, you may have imported a statement,
    labelled a payee yourself or renamed a category."""
    with data_lock(cfg):
        cats, _ = load_categories(cfg)
        save_merchants(cfg, upsert_merchants(load_merchants(cfg), [e for e in entries if e["category"] in cats]))


def run_ai_labelling(cfg: Config, retry: bool = False, on_progress: Callable[[int, int], None] | None = None) -> dict:
    """Label not-yet-asked payees with the local model, saving after every batch.
    Returns {"labelled", "total", "error"}."""
    from .ledger import load_ledger
    from .llm import LLMError, LLMUnavailable, Ollama

    queue = llm_queue(load_ledger(cfg), load_merchants(cfg), retry=retry)
    out = {"labelled": 0, "total": int(len(queue)), "error": None}
    if queue.empty:
        return out
    client = Ollama(cfg.llm)
    try:
        client.ensure_ready()
    except LLMUnavailable as exc:
        out["error"] = str(exc)
        return out
    cats, _ = load_categories(cfg)

    def on_batch(entries, done, total):
        save_ai_labels(cfg, entries)
        out["labelled"] += len(entries)
        if on_progress:
            on_progress(done, total)

    try:
        suggest_with_llm(client, cats, queue, cfg.llm.batch_size, on_batch=on_batch)
    except LLMError as exc:
        out["error"] = str(exc)
    recategorize(cfg)
    return out


def review_queue(df: pd.DataFrame, merchants: pd.DataFrame, limit: int = 20) -> pd.DataFrame:
    """Payees worth a human look, ranked by money involved: anything labelled by the AI or a
    heuristic that you have not confirmed yet. (Small models' self-reported confidence is not
    reliable enough to skip review, so it is not used to filter.)"""
    shaky = df["category_source"].isin(["none", "heuristic", "llm"])
    cand = df[shaky & (df["counterparty_key"] != "")]
    if cand.empty:
        return pd.DataFrame()
    g = cand.groupby("counterparty_key", sort=False).agg(
        name=("counterparty", lambda s: s.mode().iat[0]),
        category=("category", lambda s: s.mode().iat[0]),
        source=("category_source", lambda s: s.mode().iat[0]),
        n=("txn_id", "count"),
        out_total=("debit", "sum"),
        in_total=("credit", "sum"),
    )
    g["weight"] = g["out_total"] + g["in_total"]
    return g.sort_values("weight", ascending=False).head(limit).reset_index()
