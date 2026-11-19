"""Editing your categories, payees and rules.

Everything here changes the small CSV files under data/ (never the transactions themselves);
callers re-run categorisation afterwards, which is fast and deterministic.
"""

from __future__ import annotations

import difflib
import re
from itertools import combinations

import pandas as pd

from .categorize import (
    CATEGORY_COLUMNS,
    KINDS,
    MERCHANT_COLUMNS,
    OVERRIDE_COLUMNS,
    PAYEE_COLUMNS,
    PROTECTED,
    RULE_COLUMNS,
    _read,
    load_categories,
    load_merchants,
    load_payees,
    save_merchants,
    save_payees,
    upsert_merchants,
)
from .config import Config
from .narration import display_name
from .util import norm_space, read_csv_str, write_csv_atomic

USER_RULE_NOTE = "added in app"


class CatalogError(ValueError):
    pass


# --------------------------------------------------------------------------- categories

def _categories_frame(cfg: Config) -> pd.DataFrame:
    cats, _ = load_categories(cfg)
    return pd.DataFrame([(c.name, c.kind, c.description, c.icon) for c in cats.values()], columns=CATEGORY_COLUMNS)


def _clean_name(name: str) -> str:
    name = norm_space(name)
    if not name or len(name) > 40 or not re.search(r"[A-Za-z0-9]", name):
        raise CatalogError("A category name needs 1-40 characters, including a letter or digit.")
    return name


def create_category(cfg: Config, name: str, kind: str = "expense", icon: str = "", description: str = "") -> str:
    name = _clean_name(name)
    df = _categories_frame(cfg)
    if name.lower() in set(df["category"].str.lower()):
        raise CatalogError(f"'{name}' already exists.")
    if kind not in KINDS:
        raise CatalogError(f"Type must be one of {', '.join(KINDS)}.")
    df = pd.concat([df, pd.DataFrame([[name, kind, norm_space(description), norm_space(icon)[:4]]],
                                     columns=CATEGORY_COLUMNS)], ignore_index=True)
    write_csv_atomic(df, cfg.categories_csv)
    return name


def _replace_category_everywhere(cfg: Config, old: str, new: str) -> None:
    """Point rules, payee labels, per-transaction fixes and budgets at a different category."""
    for path, columns in ((cfg.rules_csv, RULE_COLUMNS), (cfg.merchants_csv, MERCHANT_COLUMNS),
                          (cfg.overrides_csv, OVERRIDE_COLUMNS)):
        if path.exists():
            df = _read(path, columns)
            if (df["category"] == old).any():
                df.loc[df["category"] == old, "category"] = new
                write_csv_atomic(df, path)
    if cfg.budgets_csv.exists():
        b = read_csv_str(cfg.budgets_csv)
        if "category" in b.columns and (b["category"] == old).any():
            if new in set(b["category"]):  # merging two budgets: keep the destination's
                b = b[b["category"] != old]
            else:
                b.loc[b["category"] == old, "category"] = new
            write_csv_atomic(b, cfg.budgets_csv)


def update_category(cfg: Config, name: str, new_name: str | None = None, kind: str | None = None,
                    icon: str | None = None, description: str | None = None) -> str:
    df = _categories_frame(cfg)
    if name not in set(df["category"]):
        raise CatalogError(f"No category called '{name}'.")
    row = df["category"] == name
    if kind is not None:
        if kind not in KINDS:
            raise CatalogError(f"Type must be one of {', '.join(KINDS)}.")
        df.loc[row, "kind"] = kind
    if icon is not None:
        df.loc[row, "icon"] = norm_space(icon)[:4]
    if description is not None:
        df.loc[row, "description"] = norm_space(description)
    final = name
    if new_name is not None and new_name != name:
        if name in PROTECTED:
            raise CatalogError(f"'{name}' is built in and can't be renamed (you can change its icon).")
        final = _clean_name(new_name)
        if final.lower() in set(df.loc[~row, "category"].str.lower()):
            raise CatalogError(f"'{final}' already exists - delete '{name}' and move its transactions there instead.")
        df.loc[row, "category"] = final
        _replace_category_everywhere(cfg, name, final)
    write_csv_atomic(df, cfg.categories_csv)
    return final


def delete_category(cfg: Config, name: str, move_to: str) -> None:
    """Delete a category; everything that pointed at it now points at move_to (= merge)."""
    df = _categories_frame(cfg)
    if name in PROTECTED:
        raise CatalogError(f"'{name}' is built in and can't be deleted.")
    if name not in set(df["category"]) or move_to not in set(df["category"]) or name == move_to:
        raise CatalogError("Pick an existing category to move the transactions to.")
    _replace_category_everywhere(cfg, name, move_to)
    write_csv_atomic(df[df["category"] != name], cfg.categories_csv)


# --------------------------------------------------------------------------- payees

def _payees(cfg: Config) -> pd.DataFrame:
    return load_payees(cfg)


def rename_payee(cfg: Config, key: str, name: str) -> None:
    name = norm_space(name).upper()[:60]
    df = _payees(cfg)
    if (df["key"] == key).any():
        df.loc[df["key"] == key, "display_name"] = name
    else:
        df = pd.concat([df, pd.DataFrame([[key, "", name]], columns=PAYEE_COLUMNS)], ignore_index=True)
    save_payees(cfg, df)


def merge_payees(cfg: Config, keys: list[str], into: str, name: str | None = None) -> None:
    """Treat several payees as one. `keys`/`into` are current (possibly already merged) payee keys."""
    keys = [k for k in dict.fromkeys(keys) if k and k != into]
    if not into or not keys:
        raise CatalogError("Choose at least two payees to merge.")
    df = _payees(cfg)
    rows = {r.key: [r.key, r.merged_into, r.display_name] for r in df.itertuples(index=False)}
    for k in keys:
        # anything previously merged into k now goes straight to `into`
        for row in rows.values():
            if row[1] == k:
                row[1] = into
        rows.setdefault(k, [k, "", ""])[1] = into
    target = rows.setdefault(into, [into, "", ""])
    target[1] = ""
    if name:
        target[2] = norm_space(name).upper()[:60]
    save_payees(cfg, pd.DataFrame(list(rows.values()), columns=PAYEE_COLUMNS))
    # keep your category choice: if the target has no label of yours, inherit one from a merged payee
    m = load_merchants(cfg)
    user = m[m["source"] == "user"].set_index("key")["category"].to_dict()
    if into not in user:
        inherited = next((user[k] for k in keys if k in user), None)
        if inherited:
            save_merchants(cfg, upsert_merchants(m, [{"key": into, "name": name or into, "category": inherited,
                                                      "source": "user", "confidence": "1.00", "example": ""}]))


def unmerge_payee(cfg: Config, orig_key: str) -> None:
    df = _payees(cfg)
    if not (df["key"] == orig_key).any():
        raise CatalogError("That name isn't merged into anything.")
    was = df.loc[df["key"] == orig_key, "merged_into"].iat[0]
    df.loc[df["key"] == orig_key, "merged_into"] = ""
    save_payees(cfg, df)
    if was:  # "separate" means "not the same": don't suggest merging them straight back
        ignore_duplicates(cfg, [orig_key, was])


def ignore_pair_file(cfg: Config):
    return cfg.data_dir / "not_duplicates.csv"


def ignore_duplicates(cfg: Config, keys: list[str]) -> None:
    path = ignore_pair_file(cfg)
    df = read_csv_str(path) if path.exists() else pd.DataFrame(columns=["a", "b"])
    pairs = [sorted(p) for p in combinations(sorted(set(keys)), 2)]
    df = pd.concat([df, pd.DataFrame(pairs, columns=["a", "b"])], ignore_index=True).drop_duplicates()
    write_csv_atomic(df, path)


_HONORIFICS = {"MR", "MRS", "MS", "MISS", "DR", "SHRI", "SMT", "KUM", "KUMARI"}
_FILLER = {"KUMAR", "KUMARI", "DEVI", "BAI", "BHAI", "BEN", "SINGH"}  # common middle names in Indian payee names


def _tokens(name: str) -> list[str]:
    return [t for t in re.sub(r"[^A-Z ]", " ", name.upper()).split() if t not in _HONORIFICS]


def _same_entity(a: str, b: str) -> str | None:
    """Why two payee names probably refer to the same person/merchant, or None."""
    ta, tb = _tokens(a), _tokens(b)
    if not ta or not tb:
        return None
    ca, cb = "".join(ta), "".join(tb)
    if ca == cb:
        return "same letters, different spacing"
    short, long_ = (ta, tb) if len(ta) <= len(tb) else (tb, ta)
    core_s = [t for t in short if t not in _FILLER]
    core_l = [t for t in long_ if t not in _FILLER]
    if core_s and core_s == core_l:
        return "same name apart from a middle name"
    if len(short) >= 2 and short[-1] == long_[-1]:
        # initials: "R SHARMA" ~ "RAHUL SHARMA", "RAHUL K SHARMA" ~ "RAHUL KUMAR SHARMA"
        firsts_s, firsts_l = short[:-1], long_[:-1]
        if all(any(x == y or (len(x) == 1 and y.startswith(x)) or (len(y) == 1 and x.startswith(y))
                   for y in firsts_l) for x in firsts_s):
            return "same surname, matching first name or initial"
    if len(short) >= 2 and set(short) <= set(long_):
        return "one name contains the other"
    if len(ta) == len(tb):
        # word by word: at most one word differs, and only by a near-identical spelling
        # ("VERMA"/"VERMAA" yes; "RAJESH"/"RAKESH" no - those are different names)
        diffs = [(x, y) for x, y in zip(ta, tb) if x != y]
        if len(diffs) == 1:
            x, y = diffs[0]
            if min(len(x), len(y)) >= 4 and difflib.SequenceMatcher(None, x, y).ratio() >= 0.88:
                return "almost the same spelling"
    elif min(len(ca), len(cb)) >= 8 and difflib.SequenceMatcher(None, ca, cb).ratio() >= 0.94:
        return "almost the same spelling"
    return None


def _best_reason(xs: list[str], ys: list[str]) -> tuple[str | None, str, str]:
    """The strongest reason any spelling of one payee matches any spelling of the other."""
    found = (None, "", "")
    for x in xs:
        for y in ys:
            why = _same_entity(x, y)
            if why in _STRONG:
                return why, x, y
            if why and not found[0]:
                found = (why, x, y)
    return found


_STRONG = {"same letters, different spacing", "same name apart from a middle name",
           "same surname, matching first name or initial"}


def duplicate_suggestions(df: pd.DataFrame, cfg: Config, limit: int = 40) -> list[dict]:
    """Groups of payees that look like the same entity, biggest money first."""
    if df.empty:
        return []
    ignored = set()
    path = ignore_pair_file(cfg)
    if path.exists():
        ignored = {(r.a, r.b) for r in read_csv_str(path).itertuples(index=False)}
    g = df[df["counterparty_key"] != ""].groupby("counterparty_key").agg(
        name=("counterparty", "first"), n=("txn_id", "count"), out=("debit", "sum"), inn=("credit", "sum"),
        category=("category", lambda s: s.mode().iat[0]), channel=("channel", lambda s: s.mode().iat[0]))
    g = g[~g["channel"].isin(["ATM", "INTEREST", "SWEEP", "CHARGES"])]
    names = g["name"].to_dict()
    keys = list(names)
    # every spelling a payee has had counts: after "Ramesh Kumar Sharma" is merged into "Ramesh Kumar",
    # "R Sharma" should still be offered for the combined payee
    seen = df[df["counterparty_key"].isin(keys)].groupby("counterparty_key")["orig_name"].agg(lambda s: sorted(set(s) - {""}))
    spell = {k: list(dict.fromkeys([names[k], *seen.get(k, [])])) for k in keys}
    by_first: dict[str, set[str]] = {}
    for k in keys:
        for nm in spell[k]:
            toks = _tokens(nm)
            for t in {toks[0][:3] if toks else "", toks[-1][:4] if toks else ""} - {""}:
                by_first.setdefault(t, set()).add(k)
    parent = {k: k for k in keys}
    members_of = {k: {k} for k in keys}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b) -> bool:
        """Join two groups unless you said someone in one isn't someone in the other."""
        ra, rb = find(a), find(b)
        if ra == rb:
            return True
        if any(tuple(sorted((x, y))) in ignored for x in members_of[ra] for y in members_of[rb]):
            return False
        parent[ra] = rb
        members_of[rb] |= members_of.pop(ra)
        return True

    reasons: dict[frozenset, str] = {}
    via: dict[frozenset, str] = {}
    blocked: set[frozenset] = set()
    checked = set()
    for bucket in by_first.values():
        for a, b in combinations(sorted(bucket), 2):
            pair = (a, b)
            if pair in checked or pair in ignored:
                continue
            checked.add(pair)
            why, x, y = _best_reason(spell[a], spell[b])
            if why:
                reasons[frozenset(pair)] = why
                alt = [n for n, main in ((x, names[a]), (y, names[b])) if n != main]
                if alt:
                    via[frozenset(pair)] = display_name(alt[0])
                if why in _STRONG and not union(a, b):  # only strong evidence may chain payees into groups
                    blocked.add(frozenset(pair))
    groups: dict[str, list[str]] = {}
    for k in keys:
        groups.setdefault(find(k), []).append(k)
    member_sets = [set(m) for m in groups.values() if len(m) > 1]
    for pair, why in reasons.items():  # weaker matches stay as separate pairs for you to judge
        if (why not in _STRONG or pair in blocked) and not any(pair <= s for s in member_sets):
            groups[f"pair:{'|'.join(sorted(pair))}"] = sorted(pair)
    out = []
    for members in groups.values():
        if len(members) < 2:
            continue
        members.sort(key=lambda k: -(g.at[k, "out"] + g.at[k, "inn"]))
        hit = next((frozenset((a, b)) for a, b in combinations(members, 2) if frozenset((a, b)) in reasons), None)
        why = reasons[hit] if hit else ""
        if hit in via:
            why += f" (spelled {via[hit]} before)"
        out.append({
            "reason": why,
            "total": round(float(sum(g.at[k, "out"] + g.at[k, "inn"] for k in members)), 2),
            "members": [{"key": k, "name": display_name(names[k]), "count": int(g.at[k, "n"]),
                         "out": round(float(g.at[k, "out"]), 2), "in": round(float(g.at[k, "inn"]), 2),
                         "category": g.at[k, "category"]} for k in members],
        })
    out.sort(key=lambda s: -s["total"])
    return out[:limit]


# --------------------------------------------------------------------------- rules

def list_rules(cfg: Config) -> list[dict]:
    df = _read(cfg.rules_csv, RULE_COLUMNS)
    return [{"index": i, "pattern": r.pattern, "category": r.category, "direction": r.direction or "any",
             "mine": r.note == USER_RULE_NOTE, "text": _rule_text(r.pattern) if r.note == USER_RULE_NOTE else None}
            for i, r in enumerate(df.itertuples(index=False))]


def _rule_text(pattern: str) -> str:
    return re.sub(r"\\(.)", r"\1", pattern)


def add_text_rule(cfg: Config, text: str, category: str, direction: str = "any") -> None:
    """'If the bank description contains <text>, use <category>' - your rules run before the built-in ones."""
    text = norm_space(text)
    if len(text) < 3:
        raise CatalogError("Use at least 3 characters of the description.")
    cats, _ = load_categories(cfg)
    if category not in cats:
        raise CatalogError(f"No category called '{category}'.")
    if direction not in ("any", "debit", "credit"):
        direction = "any"
    df = _read(cfg.rules_csv, RULE_COLUMNS)
    new = pd.DataFrame([[re.escape(text.upper()), category, direction, "", "", USER_RULE_NOTE]], columns=RULE_COLUMNS)
    mine = df[df["note"] == USER_RULE_NOTE]
    write_csv_atomic(pd.concat([new, mine, df[df["note"] != USER_RULE_NOTE]], ignore_index=True), cfg.rules_csv)


def delete_rule(cfg: Config, index: int) -> None:
    df = _read(cfg.rules_csv, RULE_COLUMNS)
    if not 0 <= index < len(df):
        raise CatalogError("No such rule.")
    write_csv_atomic(df.drop(df.index[index]), cfg.rules_csv)
