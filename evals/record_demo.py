"""Record what the model replies to the live demo's questions.

    python evals/record_demo.py      # needs Ollama and the model; rewrites src/fintrack/live_demo.json

The live demo (fin demo --serve) has no model. It replays these replies, and the usual code turns them into
answers. Record them again when the questions here or the prompts in ask.py change; tests/test_live_demo.py
compares the answers with the raw transactions.
"""

from __future__ import annotations

import json
import sys
import tempfile
from datetime import date
from pathlib import Path

from ask_eval import model_details

from fintrack import live_demo
from fintrack.ask import Asker
from fintrack.cli import main as fin
from fintrack.llm import Ollama
from fintrack.server import App

QUESTIONS = [
    "How much did I spend on food last month?",
    "How much did I pay Swiggy vs Zomato in 2026?",
    "How many Swiggy orders over 500 did I have in October?",
    "Compare my spending this year with last year",
    "What were my 3 largest payments last month?",
    "Top 5 payees this financial year",
    "My income and my spending in FY2025-26",
    "How much did I spend on weekends last month?",
]


class Recorder:
    """Passes everything on to the model and keeps what it replies."""

    def __init__(self, model: Ollama):
        self.model, self.replies = model, []

    def chat(self, *args, **kwargs) -> str:
        self.replies.append(self.model.chat(*args, **kwargs))
        return self.replies[-1]


def main() -> int:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        root = Path(tmp) / "demo"
        if fin(["demo", "--dir", str(root)]):
            return 1
        app = App(live_demo.check(root))
        _, edf, cats = app.load()
        model = Ollama(app.cfg.llm)
        model.ensure_ready()
        replies = {}
        for question in QUESTIONS:
            recorder = Recorder(model)
            answer = Asker(recorder, edf, cats, live_demo.TODAY, app.cfg.report.fy_start_month).ask(question)
            replies[question] = recorder.replies
            print(f"\n{question}\n  [{answer.mode}] {answer.text}")
        about = model_details(model)
    out = {"model": about["model"], "digest": about["digest"], "recorded": date.today().isoformat(), "replies": replies}
    live_demo.RECORDED.write_text(json.dumps(out, indent=1, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    print(f"\nWrote {live_demo.RECORDED}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
