# How good is `fin ask`?

`fin ask` has a small local model fill in a form, and code turns the form into SQL, dates and an answer. The
obvious alternative is to let the model write the SQL itself. This eval runs both on the same questions.

```
python evals/ask_eval.py                 # both modes on the held-out set, about 2 minutes on a small GPU
python evals/ask_eval.py --set tuning    # the set to use while changing fin ask
python evals/ask_eval.py --show          # print the tables below from the saved results; needs no model
```

It needs [Ollama](https://ollama.com) and the model (`ollama pull qwen2.5:3b`; `--model` tries another one). It
never touches your data: it builds the synthetic ledger that `fin demo` uses in a temporary folder.

## Results

<!-- results: python evals/ask_eval.py --show -->
| | Fills in a form (fintrack) | Writes SQL itself (baseline) |
|---|---|---|
| Completely right | **25 of 40 (62.5%)** | **25 of 40 (62.5%)** |
| - questions the form has fields for | 25 of 30 | 19 of 30 |
| - two-part and free-form questions | 0 of 10 | 6 of 10 |
| Partly right | 5 | 1 |
| Wrong | 10 | 11 |
| No answer | 0 | 3 |
| Time per question, median / p95 | 1.1 s / 1.3 s | 1.0 s / 4.1 s |
| Model calls per question | 1.00 | 1.15 |
| Prompt tokens per call | 1,096 | 1,124 |

| Completely right, by type | Fills in a form (fintrack) | Writes SQL itself (baseline) |
|---|---|---|
| totals | 5/5 | 4/5 |
| categories | 5/5 | 4/5 |
| payees | 4/5 | 3/5 |
| comparisons | 4/5 | 2/5 |
| top N | 4/5 | 4/5 |
| periods | 3/5 | 2/5 |
| two-part | 0/5 | 3/5 |
| free-form | 0/5 | 3/5 |

Run on 2026-12-22 with `qwen2.5:3b` (3.1B, Q4_K_M, digest `357c53fb659c`) on Ollama 0.32.15, 100% on the GPU. AMD Ryzen 5 5600H with Radeon Graphics, 7.4 GB RAM, AMD Radeon(TM) Graphics, Radeon RX 5500M, Windows 11 Home Single Language. fintrack 0.1.0.
<!-- end of results -->

Every answer, with the form or SQL behind it, is in [`results/`](results/).

Forty questions is a small set: one question is 2.5 points, so a gap of two or three questions could be luck.

## What is compared

Both modes use the same model, the same table and a prompt of about the same length.

- **Fills in a form** is `fin ask` as shipped: one call to the model. If the model marks a question as something the
  form can't express, `fin ask` falls back to model-written SQL.
- **Writes SQL itself** is fintrack's own SQL prompt used for every question. It gets the same eight worked examples as
  the form, answered in SQL. If a query fails or finds nothing it gets up to two more tries, so the baseline can use
  more model calls than the form.

The table both modes query already has clean `category`, `spend` and `income` columns. The eval measures answering
questions, not sorting transactions into categories.

## Questions and answer key

[`ask_questions.py`](ask_questions.py) has two sets of 40 questions about the 1,100 synthetic transactions, five of
each type: totals, categories, payees, comparisons, top N, periods (including the Indian financial year), two questions
in one, and free-form questions the form has no field for. This is a new set. The README used to say that every number
was right across 24 test questions; those questions weren't kept, and that result didn't reproduce here.

- **Tuning set**: for finding problems and trying out fixes.
- **Held-out set**: the published numbers. It was written before anything in `fin ask` was changed because of this
  eval, and nothing is tuned on it. It has the same author and question types as the tuning set, so it shows whether a
  fix works on new questions of a known kind, not on every question people might ask.

The right answers come from the raw transactions that `fintrack.demo` generates, using plain Python sums and hand-made
category labels. They don't use fintrack's importer, categoriser, analytics or `ask` code. The unit tests check that
the key agrees with the imported ledger on every transaction, and that a hand-written form or query for each question
gives the same answer.

## Scoring

An answer is what `fin ask` shows: the table and, in form mode, the sentence that code writes from it. (The model can
also describe a SQL result in words. That step is left out here, which makes the baseline faster and can't change its
numbers.)

| Score | Meaning |
|---|---|
| Completely right | Every number asked for is there, and clear: in a one-row table, or in a row or column that names it. "Which one is more?" is also right with only the bigger one named |
| Partly right | Some of the numbers, or the right number buried in a longer list |
| Wrong | Something else, however plausible it looks |
| No answer | An error or an empty result |

Numbers must match to within ₹1, counts exactly, and percentages to half a point. Times are from sending the question to
having the numbers, with the model already loaded.
