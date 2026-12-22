# fintrack: your bank statements, understood, on your own computer

[![tests](https://github.com/md-aafaque/fintrack/actions/workflows/tests.yml/badge.svg)](https://github.com/md-aafaque/fintrack/actions/workflows/tests.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)

Drop your Kotak or HDFC statements and those of your credit cards (PDF, Excel or CSV, any period) into a
folder, run one command, and get a phone-friendly PDF report: where money came from, where it went, how
this month compares with last month and last year, recurring payments, and anything unusual. Ask questions
in plain English ("how much did I spend on food last quarter?") answered by a small AI model running
locally. Nothing is uploaded anywhere.

**[Try the live demo](https://fintrack-live-demo.vercel.app)**: the whole app in your browser, read-only and with
made-up data. The AI model only runs on your own computer, so Ask replays its recorded replies to eight questions.

```
inbox/  ──►  fin import  ──►  data/transactions.csv  ──►  fin report  ──►  reports/*.pdf  (open on your phone)
                 │                     ▲                                     fin ask "..."
          parse + verify +       rules ▸ your labels ▸ local AI
          de-duplicate           (categories)
```

## What it looks like

All of it is the made-up data from `fin demo`.

![Searching for Swiggy orders over ₹500, then opening one day and the days around it](docs/images/search-and-day-view.gif)

**Overview**, with things to check and what is coming up:

![Overview of twelve months: totals, six things to check and the payments expected next month](docs/images/overview.png)

| Transactions: every search gets a summary | Calendar: where the month went |
|---|---|
| ![A search for swiggy >500 with its totals and a chart per month](docs/images/transactions.png) | ![October as a calendar, darker on days with more spending](docs/images/calendar.png) |
| **Ask: the answer, and how it was understood** | **Payees: one person, spelled two ways** |
| ![Two questions about Swiggy and Zomato with their answers](docs/images/ask.png) | ![Two possible duplicates, each with a merge button](docs/images/payees.png) |

**The PDF report**, sized for a phone:

<img src="docs/images/report.png" width="300" alt="First page of the October report: totals compared with September, and highlights">

## Requirements

- **Windows 10/11, Linux or macOS.** CI runs the tests on Windows and Ubuntu (Python 3.11–3.13) and
  on macOS (3.13).
- **Python 3.11 or newer**. On Windows get it from [python.org](https://www.python.org/downloads/),
  which includes the `py` launcher that `setup.bat` uses.
- **Edge, Chrome or Chromium**, which prints the PDF reports. Windows comes with Edge. If yours isn't
  found, set `FINTRACK_BROWSER` to its path. Without one, `fin report --basic` makes a plainer PDF.
- **Statements from Kotak Mahindra Bank or HDFC Bank** (savings/current accounts), and from
  [credit cards](#credit-cards) of HDFC, ICICI, Axis and SBI. HDFC and the cards are new: they were built
  from public descriptions of the formats and tested with made-up statements, not yet with real ones. If
  fintrack misreads an amount, the balances don't add up and the file isn't imported. For other banks, see
  [CONTRIBUTING.md](CONTRIBUTING.md#adding-a-bank).
- Optional: [Ollama](https://ollama.com) for the local AI features (8 GB RAM is enough).

## Quick start

1. **Get the code:** `git clone https://github.com/md-aafaque/fintrack.git` (or *Code → Download ZIP*
   on GitHub and unzip it), and open the folder.
2. **One-time setup:** on Windows, double-click `setup.bat`. It creates a Python environment in
   `%LOCALAPPDATA%\fintrack` (outside OneDrive, so thousands of library files are not synced) and
   installs everything. On Linux or macOS, run `./setup.sh`, which does the same in `.venv`.
3. **Try it with fake data first** (optional): `fin demo` builds a sample project in `demo\` from
   synthetic statements and writes two sample reports into `demo\reports\`.
4. **Download your statements** from your bank's net banking. **Excel or CSV is better than PDF**: the
   numbers come out exactly. HDFC calls its CSV file *Delimited*. Any date range works; overlapping
   ranges are fine.
5. Put the files in `inbox\` and run:

```
fin import      # parse, verify, de-duplicate, categorise, archive the originals
fin review      # 2 minutes: confirm the categories of your biggest unknown payees
fin report      # PDF for the latest month -> reports\
```

Run commands from this folder. Type `fin` in Command Prompt, `.\fin` in PowerShell, and `./fin` on
Linux and macOS (or link it once with `ln -s "$PWD/fin" ~/.local/bin/fin` and type `fin` anywhere).

## The app

Run `fin ui` (on Windows you can double-click **`Open fintrack.bat`**). It opens in your browser and
runs only on this PC; close the window to stop it.

- **Overview**: money in, spent, saved and invested with trends; highlights; where the money went
  (click a category to see its transactions); 12-month charts; recurring payments; top payees;
  balance; budgets (with what you can still spend per day while a month is running); data health.
  - **Things to check**: possible double charges (same payee, same amount, within two days),
    unusually large payments to a regular payee, big first-time payees and subscriptions whose
    price changed. Click one to see it; "Looks fine" hides it for good.
  - **Coming up**: salary, rent, SIPs, bills and subscriptions expected in the next month, and a
    projected balance (dashed, because it's an estimate) using your everyday spending rate.
- **Any period, everywhere**: the 📅 button offers quick ranges (latest month, last 30/90 days,
  last 6/12 months, this/last financial year…), any month, quarter or year, or a custom from–to.
- **Transactions**: search, filter and act.
  - The search box understands `swiggy >500`, `<=2k`, `₹1499`, `#goa` (tags), `cat:food`, and
    bare numbers, which match an amount or a UPI/reference number.
  - **Filters** add direction, amount range, payment method, tag and sort, and the account if you have
    more than one. Active filters show as chips you can remove one by one.
  - Any filtered list shows a summary (total, per month, typical and largest payment) and a
    month-by-month chart; click a month to narrow to it.
  - **View whole day** on any date opens every transaction that day (or ±1/3/7 days), with the
    running balance and your matches highlighted. Use ‹ › or the arrow keys to move between days.
  - Click a transaction for its details: balance after, reference number, source statement, other
    payments to that payee or of the same amount, a note, and tags.
  - Tick several transactions to change their category or tag them at once. **Export CSV**
    downloads exactly what's shown. **★ Save view** keeps a filter set in the sidebar.
- **Calendar**: a month as a heatmap of daily spending (darker = more, green = money in), the
  number of no-spend days, your most expensive day and an average for each day of the week.
  Click a day to open it.
- **Tags & trips**: tag transactions "Goa trip", "Diwali 2026" or "reimbursable", across any
  categories, and see each tag's total, dates and biggest categories.
- **Search everything with Ctrl+K**: jump to a payee, category, tag, page, a date ("14 oct") or a
  transaction by amount. Press ? for all keyboard shortcuts.
- **Review**: the payees worth checking, biggest first. Press Enter to confirm, 1–6 for your recent
  categories, / to search all, S to skip.
- **Payees & people**: one entry per person or merchant. **Possible duplicates** lists the same
  person spelt differently (spacing, middle names, initials, typos, including spellings already
  merged into a payee); merge them in one click, keeping the name you prefer. Merging never
  touches the transactions themselves, and you can separate a spelling again from the payee's page
  (it won't be suggested again). You can also tick payees and merge them yourself, or rename one.
  Each payee's page shows a monthly chart, the typical payment and how often you pay them.
  **People balances** shows, for everyone in the People category, what you sent, what you
  received and the net. Use it for splits, loans and family support.
- **Category pages**: click a category's name for its monthly chart, average month and top payees
  for any period.
- **Categories**: create your own (with an icon and whether it counts as spending, income, savings
  or a transfer), rename, or delete one and move its transactions elsewhere (which also merges two
  categories). Add rules like "when the description contains SHREE BALAJI, use Groceries"; your
  rules run before the built-in ones.
- **Every change has Undo** in the confirmation message.
- **Changing categories**: click any category pill to open the picker. It shows your recent
  categories, lets you type to search, and offers "＋ Create" for a new one. You can apply the
  change to one transaction or to every payment to that payee. Notes, tags and "Make a rule…" are
  in the transaction's panel. Tick several transactions to change them all at once.
- **Ask**: plain-English questions, answered on this PC.
- **Import**: drag statements in; each file shows whether its balances were verified, then the
  local AI labels new payees, with progress shown.
- **Reports**: create a PDF of any period, phone-sized or A4.
- **Settings**: your name on transfers, monthly budgets, the local AI.

**On your phone, without the cloud:** run `fin ui --phone` and open the link it prints on a
phone connected to the same Wi-Fi. The link contains a secret key; anyone without it is refused.
The app works at phone size.

PDFs are printed by Edge, Chrome or Chromium from the same design as the app, so they open
correctly in any viewer, including WPS Office.

## The monthly (or quarterly) routine

| Step | Command |
|---|---|
| Download the new statement into `inbox\` | |
| Import it | `fin import` |
| Label new payees the rules didn't know | `fin review` |
| Build the report | `fin report` (or `fin report --period 2026-Q3`, `--period FY2025-26`) |

Every report is also copied to `Latest report.pdf` in the reports folder. To read reports on your
phone with no separate app, point `reports_dir` in `config.toml` at a cloud-synced folder (e.g.
`"%OneDrive%/Money Reports"` on Windows or `"~/Dropbox/Money Reports"`) and open them in that
service's phone app. Only the PDFs sync; your statements and transactions stay on this PC.

### Or let the computer do it

After `fin schedule on`, fintrack looks into `inbox\` once a day, imports what is there and makes last
month's report as soon as the month is complete. What is left for you is to download the statements.

- **Complete** means that every account has its statement for the whole month. For a card whose
  statement ends on the 12th, that is the next one. If a statement doesn't come (a card that you didn't
  use has none), the report is made on the 20th without it.
- When a late statement or a new label changes last month or the month before, that report is made again.
- It runs at 09:00 (or `--at 21:30`), or later if the computer was off then, as long as you are logged in.
  Task Scheduler does this on Windows, launchd on macOS and systemd on Linux; without systemd, you get
  the line for cron. It needs no administrator rights.
- `fin schedule` shows what the last run did and which statement it is waiting for. The last 60 runs are in
  `data/schedule.log`. `fin schedule run` does it all now.
- It can't ask you for the password of a locked PDF, so the file stays in the inbox until you run
  `fin import`. On Windows, you can set `FIN_PDF_PASSWORD` for your account instead
  ([see below](#your-data)).
- Run `fin schedule off` before you move or delete this folder.

Periods you can use anywhere: `2026-10`, `oct-2026`, `2026-Q3` (Jul–Sep), `2026`, `FY2025-26` (or
`FY26`), `FY2025-26-Q1` (Apr–Jun), `last-month`, `last-quarter`, `ytd`, `fytd`, `last-12-months`,
`last-week`, `last-30-days`, `2026-10-03`, `2026-01..2026-03`, `2026-01-05..2026-03-31`.

## Commands

| Command | What it does |
|---|---|
| `fin` | Status: what's imported, missing periods, local AI status |
| `fin import [files]` | Import from `inbox\` (or given files/folders). `--dry-run`, `--password`, `--no-llm` |
| `fin review` | Interactive: label the payees that involve the most money |
| `fin label "RAMESH KUMAR" rent` | Label a payee for all past and future transactions |
| `fin set <id> "Travel" --note "office trip"` | Fix a single transaction (ids from `fin txns`) |
| `fin txns --search swiggy --period 2026` | List transactions (`--category`, `--uncategorized`) |
| `fin summary --period last-month` | Quick summary in the terminal |
| `fin report --period 2026-10 --open` | PDF report (`--layout a4` for a printable version, `--basic` to do without a browser) |
| `fin schedule on` | Has the import and last month's report [done by itself](#or-let-the-computer-do-it); `off`, `run`, or nothing for the status |
| `fin ask "compare my spending this year with last year"` | Plain-English questions (local AI); `fin ask` alone starts a chat |
| `fin sql "SELECT ..."` | Read-only SQL over table `txns`, for power users |
| `fin check` | Integrity check: duplicates, missing statements, balance continuity |
| `fin categorize` | Re-apply rules and labels after you edit the CSV files |
| `fin doctor` | Check installation, fonts, the browser that prints PDFs and the local AI |
| `fin demo` | A sample project with made-up data. `--serve` runs it as a [public, read-only website](docs/live-demo.md) |

## Credit cards

A card's statement goes into `inbox\` like any other. Then you see what you bought instead of one line
"Credit Card Bill".

| Card | Formats |
|---|---|
| HDFC Bank | CSV, Excel, PDF (both layouts) |
| ICICI Bank | CSV, PDF |
| Axis Bank, SBI Card | PDF |

- **Checked against its own totals.** A card's statement has no balance after each row. Instead, what you
  owed before, minus your payments, plus your purchases must be what it says you owe now. If it isn't,
  the file is refused. ICICI's CSV has no totals, so fintrack imports it but tells you that it couldn't check it.
- **Nothing counts twice.** When the card's statement shows a payment that also left one of your imported
  accounts, that bill becomes a *Self Transfer*, because the purchases are the spending. Without the
  card's statement it stays a *Credit Card Bill*. The first bill after your card data begins pays for
  purchases from before, so those are in no total.
- **Refunds** reduce their own category. Fees, interest and GST are *Fees & Charges*.
- Your balances stay those of your bank accounts. What you owe on a card isn't subtracted.
- The PDF of a card often has another password than the one of your account. Then run `fin import` once for each.
- **Another card?** Try `fin import statement.csv --account KOTAK-CARD-1234`. This reads any table with a
  date, a description and an amount as a card's.

## How it stays correct

- **Balance-chain verification.** Every bank row carries the balance after it, so each row must
  satisfy `previous balance + amount = balance`. Every imported statement is checked this way; a
  file that doesn't reconcile (a misread digit, a missing page) is **refused**, not silently imported.
- **One account stays one account.** HDFC's Delimited file doesn't say which account it is for. fintrack
  files it under the account whose rows or balances it matches, so nothing is counted twice.
- **Missing statements are detected.** The same check runs across the whole ledger, so if you
  forget a month the report and `fin check` say exactly which dates are missing.
- **Duplicates are impossible.** Each transaction gets an id from (account, date, amount, balance
  after it). The same transaction gets the same id whether it came from a PDF or a CSV, a monthly
  or a quarterly statement. Two identical ₹20 tea payments on the same day stay two payments.
  Re-importing a file is a no-op (files are also fingerprinted). On a credit card, date and amount decide,
  and two complete statements of different months never share a purchase.
- **Like-for-like comparisons.** If your data stops on the 15th, the month is compared with the
  1st–15th of earlier months, not with whole months.

## How categorisation works (and how to teach it)

First match wins:

1. `data/overrides.csv`: your fix for one transaction (`fin set`)
2. `data/merchants.csv` with `source=user`: payees you labelled (`fin review` / `fin label`)
3. Your own name (config `self_names`): transfers between your accounts become *Self Transfer*
4. `data/rules.csv`: ~35 ordered regex rules for Indian merchants (Swiggy, Zomato, Blinkit,
   Zerodha, BESCOM, IRCTC, CRED, LIC, ATM, interest, Kotak ActivMoney sweeps...)
5. The kind of transaction, for ATM cash, bank charges and interest that no rule knows. On a credit card, your
   payments and the bank's charges are recognised before the built-in rules, but after your own
6. `data/merchants.csv` with `source=llm`: the local AI's guess, made **once per payee** and saved
7. A person's name over UPI/IMPS/NEFT becomes *People*
8. Otherwise *Uncategorized*

Each category has a *kind*, so the totals mean something. **Investments** (SIPs, stocks, FD) are
savings, not spending. **Self transfers** are ignored. **Refunds** reduce the spending of the
category they belong to. **People** counts money out as spending and money in as income.

All of these are plain CSV files: open them in Excel to add rules, categories
(`categories.csv`) or monthly budgets (`budgets.csv`: `category,monthly_budget`), then run
`fin categorize`. **Close the file in Excel before running `fin`**, and don't edit
`transactions.csv` by hand (use `fin set`/`fin label`; Excel also mangles long reference numbers).

## The local AI (optional, but recommended)

fintrack uses [Ollama](https://ollama.com) with a small model (default `qwen2.5:3b`, ~2 GB, fits
8 GB RAM). Everything works without it; the AI adds:

- **Labelling unknown payees.** It's asked once per new payee, and the answer is cached in
  `merchants.csv` so it never changes behind your back. `fin review` shows every AI label you
  haven't confirmed, biggest amounts first: small models are often wrong about lesser-known
  brands, and their self-reported confidence can't be trusted.
- **`fin ask`.** The model only *understands* the question. It fills in a small structured
  query (metric, period, comparison, grouping, categories, payees) that its JSON schema
  constrains. Code then turns "last month" or "FY2025-26" into dates, builds the SQL, makes
  comparisons like-for-like, and writes the answer from the real numbers.
  **The model never produces the numbers itself.** Code also reads "my largest payment" and "orders
  over ₹400" on its own. Questions the form has no field for ("on weekends", "excluding rent") fall back
  to model-written SQL, clearly marked, with the SQL shown. The model rarely notices that a question
  doesn't fit, so code checks that too.

Does that work better than letting the model write the SQL? [`evals/`](evals/README.md) measures it: 40
held-out questions about the `fin demo` data, an answer key computed separately in code, and a baseline
where `qwen2.5:3b` writes every query itself from a prompt of about the same length.

| | Fills in a form (fintrack) | Writes SQL itself (baseline) |
|---|---|---|
| Completely right | **34 of 40 (85%)** | **26 of 40 (65%)** |
| - totals, categories, payees, comparisons, top N, periods | 28 of 30 | 20 of 30 |
| - two-part and free-form | 6 of 10 | 6 of 10 |
| Partly right | 2 | 1 |
| Wrong | 2 | 8 |
| No answer | 2 | 5 |
| Time per question, median / p95 | 1.4 s / 2.9 s | 1.3 s / 5.5 s |

The eval also shaped the design. In its first run both got 62.5%, and it showed what the form got wrong;
the table is the same held-out questions after [those fixes](evals/README.md#before-and-after).

It deliberately does **not** parse statements. A small model can silently change a digit;
deterministic parsing plus balance verification can't.

Setup: install Ollama (from [ollama.com](https://ollama.com/download), or with
`winget install Ollama.Ollama` or `brew install ollama`), then `ollama pull qwen2.5:3b`.
fintrack starts the Ollama server automatically when needed and frees the memory 5 minutes after
the last question. Ollama uses your GPU when it supports it, which is much faster than the CPU.

## Your data

```
data/transactions.csv   the ledger (one row per transaction)
data/imports.csv        every imported file: fingerprint, period, verification result
data/merchants.csv      payee -> category labels (yours and the AI's)
data/rules.csv          categorisation rules          data/categories.csv   categories and kinds
data/overrides.csv      per-transaction fixes          data/budgets.csv      monthly budgets
data/payees.csv         merged spellings and renames   data/not_duplicates.csv   "not the same" answers
data/annotations.csv    your notes and tags            data/dismissed_alerts.csv "looks fine" answers
data/views.json         saved views
data/schedule.log       what the scheduled runs did    data/scheduled_reports.csv   the reports they made
data/backups/           automatic copy of transactions.csv before every change (last 30)
statements/             original statement files, filed by account and year
```

Writes are atomic (temp file + rename), so a crash never leaves a half-written CSV. To undo an
import, copy a backup from `data/backups/` over `transactions.csv`.

**Privacy:** the only network connection is to Ollama on `127.0.0.1`. Statements, the ledger and
labels live in this folder on this PC only; if `reports_dir` points at a synced folder, only the
report PDFs leave it. Avoid a work or university OneDrive for this: the organisation can access it,
and it may be closed when you leave. Because nothing raw is in the cloud, back up `data\` and
`statements\` yourself now and then (e.g. to a USB drive).

**Password-protected PDFs:** use `fin import --password ...`, type it when asked, or set the environment
variable `FIN_PDF_PASSWORD`. If your bank and your card use different ones, add variables that start the
same, such as `FIN_PDF_PASSWORD_CARD`: fintrack tries them all. It never stores a password itself, but
Windows does if you set the variable for your account (`setx FIN_PDF_PASSWORD ...`).

## Configuration (`config.toml`)

- `[owner] self_names = ["YOUR NAME"]`: your name as it appears on transfers to your other accounts
- `[llm] model`, `enabled`: which local model to use, or turn the AI off
- `[report] layout = "phone" | "a4"`, `fy_start_month = 4`
- `[paths]`: where data, inbox, archive and reports live

## Troubleshooting

| Symptom | Fix |
|---|---|
| "N row(s) do not reconcile", or "... but it says ₹..." for a credit card | The file is damaged, a page is missing, or fintrack misread it. Download it again, preferably as CSV/Excel. `--force` imports anyway (not recommended) |
| "no transaction table found" | A layout fintrack doesn't know yet. Try the Excel/CSV download; if the PDF is the only option, the parser is easy to extend (`src/fintrack/parsing/grid.py` synonyms) |
| "Ollama installation is incomplete" | Reinstall Ollama from ollama.com (`winget install Ollama.Ollama`) |
| `ollama list` says "could not locate ollama app" | Harmless (the tray app isn't installed): run `ollama serve` in another window first, or just use `fin`, which starts it itself |
| "No Chrome, Chromium or Edge was found" | Install one, or set `FINTRACK_BROWSER` to its path. `fin report --basic` works without |
| "Could not write ... open in Excel?" | Close the CSV in Excel and run again |
| Missing statement warning | Import the statement for the dates shown |
| The scheduled report doesn't come | `fin schedule` shows what the last run said and which statement is missing |

## For developers

Python 3.11+, `src/fintrack/`:

| Module | Role |
|---|---|
| `parsing/` | file sniffing → grid → header detection by synonyms → rows → balance-chain verification. PDFs: ruled-table, horizontal-rule and word-position strategies, best one wins. `cards.py`: credit cards, checked against their totals |
| `ledger.py`, `locking.py` | CSV store, deterministic ids, overlap-safe merge, backups; one change at a time, also between programs |
| `reconcile.py` | ledger-wide balance continuity and statement coverage |
| `narration.py` | channel and payee from UPI/IMPS/NEFT/card narrations |
| `categorize.py` | precedence engine, matching card bills with their payment, LLM batch labelling with JSON-schema output |
| `analytics.py` | periods (incl. Indian FY), like-for-like comparisons, recurring detection, insights |
| `charts.py`, `report.py` | matplotlib charts (CVD-checked palette) and the reportlab PDF |
| `ask.py` | question → form (JSON schema) → SQL → answer sentence; model-written SQL as the fallback, behind an SQLite authorizer (SELECT only) with retry-on-error |
| `explore.py` | search syntax, filters, day view, calendar, upcoming payments and projection, alerts, people, profiles, global search |
| `catalog.py` | categories, payee merges/renames, duplicate suggestions, user rules |
| `dashboard.py`, `printing.py` | the overview payload shared by app and PDF; PDF printing through Edge/Chrome/Chromium |
| `server.py`, `web/` | local HTTP API (token, host check, CSP) and the single-page app (`core.js`: API, pickers, side panel, palette, routing; `views.js`: screens; `charts.js`, `overview.js`: charts and the overview shared with the PDF) |
| `monthly.py`, `scheduler.py` | which month's report is due; Task Scheduler, launchd and systemd |
| `demo.py` | synthetic statements in every format (also the test fixtures) |
| `live_demo.py`, `Dockerfile` | the [live demo](docs/live-demo.md): a public, read-only website that serves nothing but the made-up data |
| `evals/` (repo root) | measures `fin ask` against a text-to-SQL baseline |

Run tests with `"%LOCALAPPDATA%\fintrack\venv\Scripts\python.exe" -m pytest` on Windows and
`.venv/bin/python -m pytest` on Linux and macOS.

Contributions are welcome: see [CONTRIBUTING.md](CONTRIBUTING.md). Never attach real statements
to issues or pull requests.

The natural next step is more banks: add header synonyms and narration patterns.

## Disclaimer

fintrack is an independent open-source project and is not affiliated with, endorsed by or
supported by Kotak Mahindra Bank, HDFC Bank or any other bank or card issuer. Its numbers come from your statements and
can be wrong if a statement is; always check important figures against your bank. It is not
financial, tax or investment advice.

## License

[MIT](LICENSE)
