# Contributing to fintrack

Thanks for helping! Bug reports, new bank formats and fixes are all welcome.

## Never share real financial data

**Do not attach real bank statements, `transactions.csv`, reports or screenshots of your
data to issues or pull requests.** GitHub issues are public and can't be fully deleted.

When a statement doesn't parse, describe its layout instead: the column headers, the date
format, and one or two rows **with names, account numbers, reference numbers and amounts
replaced by made-up values**. `fin demo` and `src/fintrack/demo.py` show how to build fully
synthetic statements; tests should use those, never real ones.

## Development setup

Requires Python 3.11+.

```
git clone https://github.com/md-aafaque/fintrack.git
cd fintrack
python -m venv .venv
.venv\Scripts\activate          # macOS/Linux: source .venv/bin/activate
pip install -e ".[dev]"
python -m pytest
```

`fin.bat` and `./fin` use `.venv` automatically when it exists.

## Pull requests

- Keep each pull request to one change, and add or update tests for it (`tests/`).
- Run `python -m pytest` before opening the pull request; CI runs the same tests on Windows,
  Ubuntu and macOS. Mark a test that only makes sense on one system instead of deleting it.
  One test registers a real scheduled job and removes it again. It only runs if
  `FINTRACK_TEST_SCHEDULER=1` is set, as it is on CI.
- Parsing must stay deterministic. The local AI is never used to read statements, because a
  model can silently change a digit (see "How it stays correct" in the README).
- No new network connections. fintrack talks only to Ollama on `127.0.0.1`.
- Update `CHANGELOG.md` under an "Unreleased" heading.

## Adding a bank

Most of the work is in `src/fintrack/parsing/grid.py` (header synonyms) and
`src/fintrack/narration.py` (UPI/IMPS/NEFT narration patterns). Start with a synthetic sample of every
format that the bank offers, and test that each one reads exactly: `tests/hdfc.py` and
`tests/test_hdfc.py` do this for HDFC. Leave `demo.py` as it is, because the numbers in `evals/` and the
live demo depend on its data.

Credit cards have their own reader, `src/fintrack/parsing/cards.py`, because their statements have totals
instead of a balance after each row. Its samples are in `tests/cards.py`.
