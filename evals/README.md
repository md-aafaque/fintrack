# How good is `fin ask`?

`fin ask` has a small local model fill in a form, and code turns the form into SQL, dates and an answer. The
obvious alternative is to let the model write the SQL itself. This eval runs both on the same questions.

```
python evals/ask_eval.py                 # both modes on the held-out set, about 2 minutes on a small GPU
python evals/ask_eval.py --set tuning    # the set to use while changing fin ask
python evals/ask_eval.py --show          # print the tables below from the saved results; needs no model
```

It needs [Ollama](https://ollama.com) and the model (`ollama pull qwen2.5:3b`; `--model` tries another one). It
never touches your data: it imports the synthetic transactions behind `fin demo` into a temporary folder.

## Results

<!-- results: python evals/ask_eval.py --show -->
| | Fills in a form (fintrack) | Writes SQL itself (baseline) |
|---|---|---|
| Completely right | **34 of 40 (85%)** | **26 of 40 (65%)** |
| - totals, categories, payees, comparisons, top N, periods | 28 of 30 | 20 of 30 |
| - two-part and free-form | 6 of 10 | 6 of 10 |
| Partly right | 2 | 1 |
| Wrong | 2 | 8 |
| No answer | 2 | 5 |
| Time per question, median / p95 | 1.4 s / 2.9 s | 1.3 s / 5.5 s |
| Questions sent to model-written SQL | 5 | 40 |
| Model calls per question | 1.18 | 1.30 |
| Prompt tokens per call | 1,555 | 1,468 |

| Completely right, by type | Fills in a form (fintrack) | Writes SQL itself (baseline) |
|---|---|---|
| totals | 5/5 | 4/5 |
| categories | 4/5 | 4/5 |
| payees | 4/5 | 1/5 |
| comparisons | 5/5 | 3/5 |
| top N | 5/5 | 5/5 |
| periods | 5/5 | 3/5 |
| two-part | 3/5 | 3/5 |
| free-form | 3/5 | 3/5 |

Only the form is right on 9 questions, and only the baseline on 1. If the two were equally good, a split at least this uneven would have a probability of 0.02 (exact McNemar test).

Run on 2026-12-22 with `qwen2.5:3b` (3.1B, Q4_K_M, digest `357c53fb659c`) on Ollama 0.32.15, 100% on the GPU. AMD Ryzen 5 5600H with Radeon Graphics, 7.4 GB RAM, AMD Radeon(TM) Graphics, Radeon RX 5500M, Windows 11 Home Single Language. fintrack 0.1.0 at commit `246a42e`.
<!-- end of results -->

Every answer, with the form or SQL behind it, is in [`results/`](results/).

Forty questions is a small set: one question is 2.5 points, and the 95% interval around 34 of 40 is 71% to 93%.

## Before and after

The first run was on `fin ask` as released in 0.1.0, and it showed no advantage over plain text-to-SQL. The tuning set
showed why, and each problem is now fixed in code or in the prompt:

- Questions the form has no field for ("orders over ₹400", "on weekends") were forced into the closest form. The model
  is told to say so, but never did. Code now checks for them and uses the free-form query.
- Two-part questions ("my income and my spending") had room for one figure.
- A period that code couldn't read silently became all the data, and "top 3 months" listed the first three.
- The model made up periods (an "average Uber fare" for this month) and dropped categories ("top 3 subscriptions").
- The free-form query's prompt had no worked examples (the baseline already had eight), and it offered a signed `amount`
  column that the model misread. Both now share the same twelve examples, without that column.

| Completely right | fintrack 0.1.0 | Now |
|---|---|---|
| Fills in a form (fintrack) | 25 of 40 (62.5%) | **34 of 40 (85%)** |
| - totals | 5/5 | 5/5 |
| - categories | 5/5 | 4/5 |
| - payees | 4/5 | 4/5 |
| - comparisons | 4/5 | 5/5 |
| - top N | 4/5 | 5/5 |
| - periods | 3/5 | 5/5 |
| - two-part | 0/5 | 3/5 |
| - free-form | 0/5 | 3/5 |
| Writes SQL itself (baseline) | 25 of 40 (62.5%) | **26 of 40 (65%)** |
| - totals | 4/5 | 4/5 |
| - categories | 4/5 | 4/5 |
| - payees | 3/5 | 1/5 |
| - comparisons | 2/5 | 3/5 |
| - top N | 4/5 | 5/5 |
| - periods | 2/5 | 3/5 |
| - two-part | 3/5 | 3/5 |
| - free-form | 3/5 | 3/5 |

On the tuning set the form went from 23 to 40 of 40 and the baseline from 25 to 29. Held out, the form gets 34: that
difference is why there are two sets. The held-out set was run once before these changes and once after, and its
individual answers weren't looked at in between. (The second run first stopped on a crash, before showing any score: the
model had listed twelve months as the period. The fix was the existing rule that a period code can't read goes to the
free-form query.)

A third run followed one more change: code now reads "my largest payment" and "orders over ₹500" by itself instead of
sending them to the free-form query. That came from trying the app, not from either set, and it left both scores as they
were. The numbers above are from this run, because they should describe the code in this repository. They hold for
releases 0.2.0 to 0.4.0: since that commit, only the sentence that goes with a free-form result has changed, and the eval
doesn't use it. To check that, the set was run a fourth time for release 0.4.0, and both sides got the same result on
every question.

## What is compared

Both modes use the same model, the same table and a prompt of about the same length.

- **Fills in a form** is `fin ask` as shipped. The model fills in the form in one call, after code has read any amount
  limit or word like "largest" itself. If code finds that the form doesn't fit the question, or the model says so,
  `fin ask` falls back to model-written SQL.
- **Writes SQL itself** is that same fallback, used for every question. Its prompt has the same twelve worked examples
  as the form's, answered in SQL. If a query fails or finds nothing it gets up to two more tries.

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
  fix works on new questions of a known kind, not on every question people might ask. A unit test checks that no worked
  example in the prompts is nearly the same as a question in either set.

The right answers come from the raw transactions that `fintrack.demo` generates, using plain Python sums and hand-made
category labels. They don't use fintrack's importer, categoriser, analytics or `ask` code. The unit tests check that
the key agrees with the imported ledger on every transaction, and that a hand-written form or query for each question
gives the same answer.

## Scoring

An answer is what `fin ask` shows: the table and, in form mode, the sentence that code writes from it. (For a SQL
result, code only repeats the number or counts the rows. That line isn't scored, because the table already is.)

| Score | Meaning |
|---|---|
| Completely right | Every number asked for is there, and clear: in a one-row table, or in a row or column that names it. "Which one is more?" is also right with only the bigger one named |
| Partly right | Some of the numbers, or the right number buried in a longer list |
| Wrong | Something else, however plausible it looks |
| No answer | An error or an empty result |

Numbers must match to within ₹1, counts exactly, and percentages to half a point. Times are from sending the question to
having the numbers, with the model already loaded.
