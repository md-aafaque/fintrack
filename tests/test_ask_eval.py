"""Checks the fin ask eval without a model: the answer key, the scoring rules, and the deterministic half of
fin ask (periods, query building, like-for-like comparisons), which must turn a correctly filled-in form into the
right numbers. The eval itself needs Ollama: python evals/ask_eval.py"""

import json
from collections import Counter
from datetime import date
from pathlib import Path

import pandas as pd
import pytest
from ask_eval import RESULTS, SQL_EXAMPLES, VERDICTS, WritesSql, details, headline, main, score, summarise
from ask_questions import HELD_OUT, QUESTIONS, ROWS, SETS, TODAY, TYPES

from fintrack import analytics as an
from fintrack.ask import _INTENT_EXAMPLES, Asker, QuerySpec, build_db, run_sql, run_structured
from fintrack.categorize import load_categories
from fintrack.ledger import load_ledger

REPO = Path(__file__).parents[1]
BY_ID = {q.id: q for q in QUESTIONS}


@pytest.fixture(scope="module")
def cats(imported_project):
    return load_categories(imported_project)[0]


@pytest.fixture(scope="module")
def edf(imported_project, cats):
    return an.enrich(load_ledger(imported_project), cats)


@pytest.fixture(scope="module")
def answer(edf, cats):
    """Run a reference answer the way fin ask would, minus the model."""
    conn = build_db(edf)
    first, last = date.fromisoformat(edf["date"].min()), date.fromisoformat(edf["date"].max())

    def run(reference):
        if isinstance(reference, str):
            return run_sql(conn, reference), ""
        res = run_structured(conn, QuerySpec.from_json(reference, cats), TODAY, first, last)
        return res.table, res.text

    return run


# --------------------------------------------------------------------------- the answer key

def test_answer_key_and_imported_ledger_agree_on_every_transaction(edf):
    key = Counter((r.date.isoformat(), r.paise, r.category, r.kind) for r in ROWS)
    ledger = Counter((r.date, round(r.amount * 100), r.category, r.kind) for r in edf.itertuples())
    assert key == ledger


TOP_MONTHS = pytest.mark.xfail(strict=True, reason="'top N months' lists the first N months, not the N highest")


@pytest.mark.parametrize("q", [pytest.param(q, id=q.id, marks=[TOP_MONTHS] if q.id in ("top-3", "top-10") else [])
                               for q in QUESTIONS])
def test_reference_answer_is_right(q, answer):
    table, sentence = answer(q.reference)
    assert score(q, table, sentence) == "correct", f"{q.text}\n{sentence}\n{table}\nexpected {q.answers}"


def test_question_sets_are_balanced_and_new():
    assert len(BY_ID) == len(QUESTIONS) == len({q.text.casefold() for q in QUESTIONS}) == 80
    for questions in SETS.values():
        assert Counter(q.type for q in questions) == dict.fromkeys(TYPES, 5) and len(TYPES) == 8
    # a question that is also a worked example in the prompt would be a giveaway
    ctx = {"example_month_label": "August 2025", "prev_year": 2025}
    assert not {q.format(**ctx).casefold() for q, _ in _INTENT_EXAMPLES} & {q.text.casefold() for q in QUESTIONS}


def test_baseline_examples_are_correct_sql(edf, cats, answer):
    asker = WritesSql(None, edf, cats, TODAY)
    for (question, form), sql in zip(_INTENT_EXAMPLES, SQL_EXAMPLES, strict=True):
        want, _ = answer(asker._fill(form))
        got, _ = answer(sql)
        if form["compare"] == "none":
            assert sorted(got.iloc[:, -1].dropna()) == sorted(want.iloc[:, -1].dropna()), question
        else:  # the form trims to the same months of both years, which plain SQL doesn't: just check that it runs
            assert not got.empty, question
    shots = asker._sql_messages("How much?")
    assert len(shots) == 2 + 2 * len(_INTENT_EXAMPLES) and shots[-1]["content"] == "How much?"


# --------------------------------------------------------------------------- the scoring rules

def table(*rows, **columns):
    return pd.DataFrame(list(rows)) if rows else pd.DataFrame(columns)


@pytest.mark.parametrize("qid, result, verdict", [
    ("total-1", table(value=[82233.0]), "correct"),
    ("total-1", table(total=[-82232.4]), "correct"),  # within a rupee, and a minus sign for money out is fine
    ("total-1", table(value=[82235.0]), "wrong"),
    ("total-1", table(month=["2026-09", "2026-10"], spent=[75776.0, 82233.0]), "partial"),  # buried in a list
    ("total-1", table(value=[None]), "no answer"),
    ("total-3", table(saved=[-25595.0]), "wrong"),  # overspending is not saving
    ("total-5", table(n=[60]), "wrong"),  # counts must be exact
    ("compare-1", table(month=["2026-09", "2026-10"], spent=[2891.0, 9894.0]), "correct"),
    ("compare-1", table(month=["2026-09", "2026-10"], spent=[9894.0, 2891.0]), "wrong"),  # right numbers, wrong months
    ("compare-1", table(september=[2891.0], october=[9894.0]), "correct"),
    ("compare-1", table(value=[9894.0]), "partial"),  # which month is that?
    ("compare-1", table(month=["2026-10"], spent=[9894.0]), "correct"),  # the question was which one is more
    ("compare-1", table(month=["2026-09"], spent=[2891.0]), "partial"),
    ("compare-2", table(counterparty=["UBER INDIA", "RAPIDO"], paid=[12554.0, 8868.0]), "correct"),
    ("compare-3", table(quarter=["2026-Q2", "2026-Q3"], spent=[17241.0, 28114.0]), "correct"),
    ("compare-3", table(quarter=["2026-Q3"], spent=[28114.0]), "partial"),
    ("compare-3", table(difference=[10873.0]), "correct"),
    ("compare-2", table(value=[1234567.0]), "wrong"),  # "Uber or Rapido" answered with all spending
    ("top-5", table(payee=["Netflix", "Disney Hotstar", "Spotify"], paid=[12331, 4495, 2261]), "correct"),
    ("top-5", table(payee=["Netflix", "Disney Hotstar", "Spotify", "YouTube"], paid=[12331, 4495, 2261, 447]), "partial"),
    ("top-5", table(payee=["Netflix", "Disney Hotstar", "Spotify"]), "correct"),  # which ones, without amounts
    ("two-1", table(income=[105379.57], spending=[75775.52]), "correct"),
    ("two-1", table(value=[75776.0]), "partial"),
    ("free-3", table(share=[0.0666]), "correct"),  # a fraction or a percentage
    ("free-3", table(share=[8.0]), "wrong"),
    ("free-4", table(date=["2026-10-03"]), "correct"),
    ("free-4", table(date=["2026-10-13"]), "wrong"),
])
def test_scoring(qid, result, verdict):
    assert score(BY_ID[qid], result) == verdict


def test_scoring_reads_the_sentence_too():
    long = table(Category=["Rent & Home", "People", "Food & Dining"], Spending=[264000.0, 1.0, 2.0])
    said = "Spending by category in FY2025-26: Rent & Home (₹2,64,000), ...; 17 in all, totalling ₹10,50,808."
    assert score(BY_ID["two-4"], long, said) == "correct"
    assert score(BY_ID["two-4"], long) == "partial"
    # the year in a sentence is not an amount
    assert score(BY_ID["payee-2"], table(Transactions=[7]), "Transactions with Blinkit in 2026: 7.") == "wrong"


def test_summary_counts_and_times():
    answers = [{"type": "totals", "verdict": v, "seconds": s, "calls": 1, "prompt_tokens": 1000, "output_tokens": 50}
               for v, s in [("correct", 1.0), ("correct", 2.0), ("wrong", 3.0)]]
    s = summarise(answers)
    assert (s["correct"], s["wrong"], s["median_seconds"], s["p95_seconds"]) == (2, 1, 2.0, 2.9)
    assert s["correct_by_type"] == {"totals": "2/3"}


# --------------------------------------------------------------------------- published numbers

@pytest.fixture(scope="module")
def saved():
    return json.loads((RESULTS / "qwen2.5-3b.json").read_text(encoding="utf-8"))


def test_saved_results_are_scored_by_the_current_rules(saved):
    for mode, answers in saved["answers"].items():
        assert [a["id"] for a in answers] == [q.id for q in HELD_OUT] and {a["verdict"] for a in answers} <= set(VERDICTS)
        for a in answers:
            if a["rows"] <= 12:  # longer tables are cut in the file
                shown = score(BY_ID[a["id"]], pd.DataFrame(a["table"]) if a["table"] else None, a["sentence"])
                assert shown == a["verdict"], (mode, a["id"])
        assert summarise(answers) == saved["summary"][mode]


@pytest.mark.parametrize("path, render", [("README.md", headline), ("evals/README.md", details)])
def test_readme_shows_the_saved_results(saved, path, render):
    assert render(saved) in (REPO / path).read_text(encoding="utf-8"), "paste in: python evals/ask_eval.py --show"


def test_eval_is_skipped_without_ollama(monkeypatch, capsys):
    monkeypatch.setattr("ask_eval.MeteredOllama.is_up", lambda self: False)
    monkeypatch.setattr("ask_eval.MeteredOllama.start_server", lambda self: False)
    assert main(["--skip-without-ollama"]) == 0
    assert capsys.readouterr().out.startswith("Skipped: ")
