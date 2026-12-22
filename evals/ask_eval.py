"""Score ``fin ask`` on a fixed set of questions, against a baseline that writes SQL directly.

    python evals/ask_eval.py                 both modes on the held-out set; saves evals/results/<model>.json
    python evals/ask_eval.py --set tuning    the set to use while changing fin ask; nothing is saved
    python evals/ask_eval.py --show          print the tables from the saved results; needs no model

evals/results/ also keeps the run on fin ask as released in 0.1.0, before this eval led to any changes.

It needs Ollama and the model, and uses only the synthetic ledger that ``fin demo`` makes, in a temporary folder.
What is measured and how answers are scored: evals/README.md. Questions and answer key: ask_questions.py.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import platform
import re
import statistics
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict
from datetime import date
from pathlib import Path

import pandas as pd
from ask_questions import SETS, TODAY, TYPES, Fact, Question
from rich.console import Console

from fintrack import __version__
from fintrack import analytics as an
from fintrack.ask import Asker
from fintrack.categorize import load_categories
from fintrack.cli import cmd_init
from fintrack.config import load_config
from fintrack.defaults import DEFAULT_CONFIG_TOML
from fintrack.demo import OWNER, generate, write_csv
from fintrack.importer import run_import
from fintrack.ledger import load_ledger
from fintrack.llm import LLMError, LLMUnavailable, Ollama

RESULTS = Path(__file__).parent / "results"
MODES = {"form": "Fills in a form (fintrack)", "sql": "Writes SQL itself (baseline)"}
VERDICTS = {"correct": "Completely right", "partial": "Partly right", "wrong": "Wrong", "no answer": "No answer"}
GROUPS = {"totals, categories, payees, comparisons, top N, periods": TYPES[:6], "two-part and free-form": TYPES[6:]}


# --------------------------------------------------------------------------- setting up

class MeteredOllama(Ollama):
    """Keeps what each call to the model used."""
    calls: list[dict]

    def _request(self, path: str, payload: dict | None = None, timeout: float = 5.0) -> dict:
        data = super()._request(path, payload, timeout)
        if path == "/api/chat":
            self.calls.append({"prompt": data.get("prompt_eval_count", 0), "output": data.get("eval_count", 0)})
        return data


def demo_ledger(folder: Path):
    """The synthetic ledger that `fin demo` makes, imported the normal way (as one CSV, to save time)."""
    (folder / "config.toml").write_text(
        DEFAULT_CONFIG_TOML.replace("self_names = []", f'self_names = ["{OWNER}"]'), encoding="utf-8")
    cfg = load_config(folder)
    cmd_init(cfg, argparse.Namespace(quiet=True), Console(quiet=True))
    txns = generate()
    statement = folder / "SAMPLE.csv"
    write_csv(statement, txns, txns[0].date, txns[-1].date)
    results, ledger = run_import(cfg, [statement])
    if len(ledger) != len(txns):
        raise RuntimeError(f"Expected {len(txns)} synthetic transactions, got {len(ledger)}: {results}")
    cats, _ = load_categories(cfg)
    return cfg, an.enrich(load_ledger(cfg), cats, cfg.report.fy_start_month), cats


# --------------------------------------------------------------------------- scoring

TOLERANCE = {"money": 1.0, "net": 1.0, "count": 0.0, "pct": 0.5}  # rupees, rupees, exact, percentage points
_NOT_AMOUNTS = {"year", "month", "day", "date", "quarter", "fy", "id", "weekday"}
_DATES = re.compile(r"FY\d{4}-\d{2}|\d{4}-\d{2}(-\d{2})?|(\d{1,2} )?[A-Z][a-z]{2,8} \d{4}|\bQ[1-4]\b|\b20\d\d\b")


def number(cell) -> float | None:
    if cell is None or isinstance(cell, bool):
        return None
    try:
        n = float(re.sub(r"[₹,%\s]", "", cell) if isinstance(cell, str) else cell)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(n) else n


def close(fact: Fact, n: float) -> bool:
    tries = [n] if fact.unit == "net" else [n, -n]  # spending shown as a negative number is still right
    if fact.unit == "pct":
        tries.append(100 * n)  # 0.07 for 7%
    return any(abs(t - fact.value) <= TOLERANCE[fact.unit] for t in tries)


def mentions(cell, labels: tuple[str, ...]) -> bool:
    if isinstance(cell, float):
        return False  # an amount is not a name
    text = str(cell).casefold()
    return any(text == x.casefold() if len(x) <= 2 else re.search(rf"(?<!\d){re.escape(x.casefold())}(?!\d)", text)
               for x in labels)


def _amounts(table: pd.DataFrame, row) -> dict[str, float]:
    found = {c: number(row[c]) for c in table.columns if str(c).casefold() not in _NOT_AMOUNTS}
    return {c: n for c, n in found.items() if n is not None}


def in_table(fact: Fact, table: pd.DataFrame) -> bool:
    """The number is there, in a row or column that says what it is. A one-row table needs no names, unless the
    name is what was asked for."""
    named_columns = [c for c in table.columns if mentions(str(c), fact.labels)]
    for _, row in table.iterrows():
        amounts = _amounts(table, row)
        if any(mentions(v, fact.labels) for v in row):
            if fact.value is None or not amounts or any(close(fact, n) for n in amounts.values()):
                return True  # with no amounts at all, the names are the answer ("top 5 categories")
        elif fact.value is not None and (named_columns or (len(table) == 1 and not fact.named)):
            if any(close(fact, amounts[c]) for c in named_columns or amounts if c in amounts):
                return True
    return False


def in_sentence(fact: Fact, sentence: str) -> bool:
    if fact.labels and not mentions(sentence, fact.labels):
        return False
    numbers = [number(x) for x in re.findall(r"-?₹?-?\d[\d,]*(?:\.\d+)?", _DATES.sub(" ", sentence))]
    return fact.value is None or any(close(fact, n) for n in numbers if n is not None)


def _buried(fact: Fact, table: pd.DataFrame) -> bool:
    """In there somewhere, for example one month in a list of all months. A number listed under the wrong name
    doesn't count, and neither do small counts, which turn up by chance."""
    if fact.value is None or fact.unit == "count":
        return False
    return any(close(fact, n) for _, row in table.iterrows() for n in _amounts(table, row).values()
               if not fact.labels or not any(isinstance(v, str) for v in row))


def score(q: Question, table: pd.DataFrame | None, sentence: str = "") -> str:
    """correct | partial | wrong | no answer"""
    if table is None or table.empty or bool(table.isna().all().all()):
        return "no answer"
    short = q.max_rows is None or len(table) <= q.max_rows
    verdicts = set()
    for facts in q.answers:
        given = [in_sentence(f, sentence) or (short and in_table(f, table)) for f in facts]
        if all(given):
            return "correct"
        verdicts.add("partial" if any(given) or any(in_table(f, table) or _buried(f, table) for f in facts) else "wrong")
    return "partial" if "partial" in verdicts else "wrong"


# --------------------------------------------------------------------------- running it

def run_mode(mode: str, questions: list[Question], client: MeteredOllama, edf, cats, fy_start: int,
             quiet: bool = False) -> list[dict]:
    asker = Asker(client, edf, cats, TODAY, fy_start)
    ask = asker.ask if mode == "form" else asker.ask_sql  # the baseline is fin ask's own fallback, used for everything
    ask("What did I spend on insurance in 2025?", phrase=False)  # not scored: loads the model and its prompt
    out = []
    for q in questions:
        asker.history.clear()  # every question stands alone
        client.calls.clear()
        ans, error = None, ""
        start = time.perf_counter()
        try:
            ans = ask(q.text, phrase=False)  # time to the numbers, without a model-written sentence about them
        except LLMUnavailable:
            raise
        except LLMError as exc:
            error = str(exc)
        seconds = time.perf_counter() - start
        verdict = score(q, ans.result, ans.text) if ans else "no answer"
        out.append({
            "id": q.id, "type": q.type, "question": q.text, "verdict": verdict, "seconds": round(seconds, 2),
            "calls": len(client.calls), "prompt_tokens": sum(c["prompt"] for c in client.calls),
            "output_tokens": sum(c["output"] for c in client.calls), "answered_with": ans.mode if ans else None,
            "form": asdict(ans.spec) if ans and ans.spec else None,
            "sentence": ans.text if ans else "", "sql": ans.sql if ans else "", "error": error,
            "rows": len(ans.result) if ans else 0,
            "table": json.loads(ans.result.head(12).to_json(orient="records", force_ascii=False)) if ans else [],
        })
        if not quiet:
            print(f"  {verdict:9} {seconds:5.1f} s  {q.id:11} {q.text}", flush=True)
    return out


def _p95(values: list[float]) -> float:
    return statistics.quantiles(values, n=20, method="inclusive")[18] if len(values) > 1 else values[0]


def summarise(answers: list[dict]) -> dict:
    seconds = [a["seconds"] for a in answers]
    verdicts = [a["verdict"] for a in answers]
    return {
        "questions": len(answers), **{v: verdicts.count(v) for v in VERDICTS},
        "median_seconds": round(statistics.median(seconds), 2), "p95_seconds": round(_p95(seconds), 2),
        "calls_per_question": round(statistics.mean(a["calls"] for a in answers), 2),
        "prompt_tokens_per_call": round(sum(a["prompt_tokens"] for a in answers) / max(1, sum(a["calls"] for a in answers))),
        "output_tokens_per_question": round(statistics.mean(a["output_tokens"] for a in answers)),
        "correct_by_type": {t: f"{sum(a['verdict'] == 'correct' for a in answers if a['type'] == t)}/"
                               f"{sum(a['type'] == t for a in answers)}" for t in TYPES
                            if any(a["type"] == t for a in answers)},
    }


def _run(*cmd: str) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=20).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return ""


def commit() -> str:
    """The commit being measured, with a + if the code has changed since."""
    repo = str(Path(__file__).parents[1])
    name = _run("git", "-C", repo, "rev-parse", "--short", "HEAD")
    return name + ("+" if name and _run("git", "-C", repo, "status", "--porcelain", "src", "evals/*.py") else "")


def machine() -> dict:
    """Processor, memory and graphics card, as far as the system will say."""
    system, name, cpu, ram, gpu = platform.system(), platform.platform(), platform.processor(), 0.0, ""
    if system == "Windows":
        info = _run("powershell", "-NoProfile", "-Command",
                    "(Get-CimInstance Win32_Processor).Name; (Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory; "
                    "(Get-CimInstance Win32_OperatingSystem).Caption; (Get-CimInstance Win32_VideoController | "
                    "Where-Object { $_.PNPDeviceID -like 'PCI*' }).Name -join ', '").splitlines()
        if len(info) >= 4:
            cpu, ram, name, gpu = info[0], int(info[1]) / 2**30, info[2].removeprefix("Microsoft "), info[3]
    elif system == "Darwin":
        cpu, ram = _run("sysctl", "-n", "machdep.cpu.brand_string"), int(_run("sysctl", "-n", "hw.memsize") or 0) / 2**30
    else:
        cpu = next((x.split(":")[1] for x in _run("cat", "/proc/cpuinfo").splitlines() if "model name" in x), cpu)
        ram = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2**30
        gpu = ", ".join(x.split(": ", 1)[1] for x in _run("lspci").splitlines() if "VGA" in x or "3D controller" in x)
    return {"system": name, "processor": " ".join(cpu.split()), "ram_gb": round(ram, 1), "graphics": gpu}


def model_details(client: Ollama) -> dict:
    tag = next((m for m in client._request("/api/tags")["models"] if m["name"] in (client.model, client.model + ":latest")), {})
    loaded = next((m for m in client._request("/api/ps").get("models", []) if m["name"] == tag.get("name")), {})
    details = tag.get("details", {})
    return {"model": client.model, "digest": tag.get("digest", ""), "parameters": details.get("parameter_size", ""),
            "quantization": details.get("quantization_level", ""), "ollama": client._request("/api/version")["version"],
            "on_gpu_pct": round(100 * loaded.get("size_vram", 0) / loaded["size"]) if loaded.get("size") else None,
            "num_ctx": client.cfg.num_ctx,
            "ollama_settings": {k: v for k, v in sorted(os.environ.items())
                                if k in ("OLLAMA_FLASH_ATTENTION", "OLLAMA_KV_CACHE_TYPE", "OLLAMA_NUM_PARALLEL")}}


# --------------------------------------------------------------------------- the tables in the READMEs

def _share(n: int, total: int) -> str:
    return f"{n} of {total} ({100 * n / total:g}%)"


def headline(results: dict) -> str:
    s = results["summary"]

    def right(x: dict, types: list[str]) -> str:
        got = [[int(n) for n in x["correct_by_type"][t].split("/")] for t in types if t in x["correct_by_type"]]
        return f"{sum(g[0] for g in got)} of {sum(g[1] for g in got)}"

    lines = [f"| | {' | '.join(MODES[m] for m in s)} |", "|---|" + "---|" * len(s),
             "| Completely right | " + " | ".join(f"**{_share(x['correct'], x['questions'])}**" for x in s.values()) + " |"]
    for label, types in GROUPS.items():
        lines.append(f"| - {label} | " + " | ".join(right(x, types) for x in s.values()) + " |")
    lines += [f"| {VERDICTS[v]} | " + " | ".join(str(x[v]) for x in s.values()) + " |" for v in VERDICTS if v != "correct"]
    lines.append("| Time per question, median / p95 | " + " | ".join(
        f"{x['median_seconds']:.1f} s / {x['p95_seconds']:.1f} s" for x in s.values()) + " |")
    return "\n".join(lines)


def head_to_head(results: dict) -> str:
    form, sql = ([a["verdict"] == "correct" for a in results["answers"][m]] for m in MODES)
    only_form, only_sql = (sum(x and not y for x, y in pairs) for pairs in (zip(form, sql), zip(sql, form)))
    n = only_form + only_sql
    p = min(1.0, 2 * sum(math.comb(n, i) for i in range(min(only_form, only_sql) + 1)) / 2**n)
    return (f"Only the form is right on {only_form} questions, and only the baseline on {only_sql}. If the two were equally "
            f"good, a split at least this uneven would have a probability of {p:.2f} (exact McNemar test).")


def details(results: dict) -> str:
    s, r = results["summary"], results["run"]
    model_sql = {m: sum(a["answered_with"] != "structured" for a in results["answers"][m]) for m in s}
    lines = [headline(results),
             "| Questions sent to model-written SQL | " + " | ".join(str(n) for n in model_sql.values()) + " |",
             "| Model calls per question | " + " | ".join(f"{x['calls_per_question']:.2f}" for x in s.values()) + " |",
             "| Prompt tokens per call | " + " | ".join(f"{x['prompt_tokens_per_call']:,}" for x in s.values()) + " |",
             "", f"| Completely right, by type | {' | '.join(MODES[m] for m in s)} |", "|---|" + "---|" * len(s)]
    lines += [f"| {t} | " + " | ".join(x["correct_by_type"].get(t, "-") for x in s.values()) + " |" for t in TYPES]
    if len(s) == len(MODES):
        lines += ["", head_to_head(results)]
    m, h = r["model"], r["machine"]
    lines += ["", f"Run on {r['date']} with `{m['model']}` ({m['parameters']}, {m['quantization']}, digest "
                  f"`{m['digest'][:12]}`) on Ollama {m['ollama']}, {m['on_gpu_pct']}% on the GPU. {h['processor']}, "
                  f"{h['ram_gb']} GB RAM, {h['graphics'] or 'graphics card unknown'}, {h['system']}. fintrack {r['fintrack']}"
                  + (f" at commit `{r['commit']}`." if r.get("commit") else ".")]
    return "\n".join(lines)


def before_and_after(old: dict, new: dict) -> str:
    """Both modes, as released in 0.1.0 and now, on the same held-out questions."""
    lines = ["| Completely right | fintrack 0.1.0 | Now |", "|---|---|---|"]
    for mode, name in MODES.items():
        a, b = old["summary"][mode], new["summary"][mode]
        lines.append(f"| {name} | {_share(a['correct'], a['questions'])} | **{_share(b['correct'], b['questions'])}** |")
        lines += [f"| - {t} | {a['correct_by_type'][t]} | {b['correct_by_type'][t]} |" for t in TYPES]
    return "\n".join(lines)


def results_path(model: str) -> Path:
    return RESULTS / f"{re.sub(r'[^A-Za-z0-9.]+', '-', model)}.json"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Score fin ask against a baseline that writes SQL directly.")
    ap.add_argument("--model", help="Ollama model (default: fintrack's default)")
    ap.add_argument("--mode", choices=list(MODES), action="append", help="run one mode only (default: both)")
    ap.add_argument("--set", choices=list(SETS), default="held-out", help="which 40 questions (default: held-out)")
    ap.add_argument("--only", help="question types or ids, comma-separated, e.g. top,periods or two-3")
    ap.add_argument("--quiet", action="store_true", help="print only the totals, not each question")
    ap.add_argument("--out", type=Path, help="where to save the results")
    ap.add_argument("--show", action="store_true", help="print the tables from saved results and stop")
    ap.add_argument("--skip-without-ollama", action="store_true", help="for CI: exit 0 if there is no model to test")
    args = ap.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")

    with tempfile.TemporaryDirectory(prefix="fintrack-eval-", ignore_cleanup_errors=True) as tmp:
        cfg, edf, cats = demo_ledger(Path(tmp))
        cfg.llm.model = args.model or cfg.llm.model
        out = args.out or results_path(cfg.llm.model)
        if args.show:
            saved, first = (json.loads(p.read_text(encoding="utf-8")) if p.exists() else None
                            for p in (out, out.with_name(f"{out.stem}-v0.1.0.json")))
            print(details(saved) + (f"\n\n{before_and_after(first, saved)}" if first else ""))
            return 0
        wanted = [w.strip().casefold() for w in (args.only or "").split(",") if w.strip()]
        questions = [q for q in SETS[args.set]
                     if not wanted or any(q.type.casefold().startswith(w) or q.id == w for w in wanted)]
        client = MeteredOllama(cfg.llm)
        client.calls = []
        try:
            client.ensure_ready()
        except LLMError as exc:
            print(f"{'Skipped' if args.skip_without_ollama else 'Error'}: {exc}")
            return 0 if args.skip_without_ollama else 1
        answers = {}
        for mode in args.mode or MODES:
            print(f"{MODES[mode]}: {len(questions)} {args.set} questions, {client.model}", flush=True)
            answers[mode] = run_mode(mode, questions, client, edf, cats, cfg.report.fy_start_month, args.quiet)
        results = {"run": {"date": date.today().isoformat(), "fintrack": __version__, "commit": commit(),
                           "questions": args.set,
                           "data": f"fintrack.demo.generate(), {len(edf)} synthetic transactions",
                           "today_in_the_questions": TODAY.isoformat(),
                           "model": model_details(client), "machine": machine()},
                   "summary": {m: summarise(a) for m, a in answers.items()}, "answers": answers}
        if args.out or (args.set == "held-out" and not wanted and not args.mode):
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(json.dumps(results, indent=1, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
            print(f"\nSaved {out}")
        print("\n" + details(results))
    return 0


if __name__ == "__main__":
    sys.exit(main())
