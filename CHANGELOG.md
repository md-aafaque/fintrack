# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.4.0] - 2026-12-23

### Added
- **The monthly report by itself**: after `fin schedule on`, your computer imports the inbox once a day and makes last
  month's report as soon as every account has its statement, or on the 20th without the ones that didn't come. It makes
  the report again when a late statement or a new label changes it. Uses Task Scheduler, launchd or systemd, and needs
  no administrator rights.
- Every environment variable that starts with `FIN_PDF_PASSWORD` is tried on a locked PDF, because your bank and your
  card may use different passwords.
- **Credit cards**: statements of HDFC (CSV, Excel, both PDF layouts), ICICI (CSV, PDF), Axis (PDF) and SBI Card (PDF).
  Each is checked against its own totals and refused if it doesn't add up. Only ICICI's CSV has no totals, and fintrack
  says so. A bill paid from one of your accounts no longer counts as spending when the card's statement shows the
  payment, because its purchases do. Built from public descriptions and tested with made-up statements, like HDFC below.
- **HDFC Bank** statements (savings and current accounts): the Excel file, the Delimited text file and both PDF layouts,
  with what HDFC writes in its narrations. Built from public descriptions of the formats and tested with made-up
  statements, not yet with a real one.
- A statement without an account number, such as HDFC's Delimited file, is filed under the account whose rows or
  balances it matches. So one account can't end up in your data under two names.
- With more than one account, each transaction shows its account in the app and in `fin txns`, and Transactions has a
  filter for it. **Export CSV** has a new last column, `account`.

### Changed
- ATM cash, bank charges and interest get their category even if no rule in `rules.csv` knows them.

### Fixed
- A statement that you imported while the AI was labelling payees counted as imported, but its transactions were gone
  when the AI finished. A payee that you labelled in the meantime lost its label. Now the app, commands and the AI can
  change the data at the same time.
- `fin check` said "All good" after that had happened. **Run it once after updating:** now it shows the days as a missing
  statement, like the app does, and importing the file again (from `statements\`, for example) brings the transactions
  back.
- Importing a file from `statements\` again made a second copy of it there.
- Undo in the app also removed the labels that the AI had added since then.
- The commands left out words in square brackets, such as the `[oct]` of `statement [oct].pdf`, and turned a `:tea:` in
  a narration into a picture.
- "Missing statement" also appeared for days on which nothing happened, between two files that don't print their period
  (such as HDFC's Delimited file). Now it only appears if the balance doesn't carry on.
- The data health said "Verified" even if a statement without balances had been imported. Now it says which account has a
  statement that couldn't be checked, and so does `fin check`.
- Import page: "waiting in the inbox" stayed after the files had been imported.
- The balance check skipped rows whose balance couldn't be read, so a file could count as verified with a wrong amount
  in it. These rows are now checked together with the next one that has a balance. `fin check` does the same.
- With more than one account: the day view started with the balance of one account and ended with that of another, the
  balance chart left an account out until its first transaction of the period, and "Missing statement" didn't say which
  account it meant. Balances now always add up all accounts.
- PDFs without lines between the columns: a description that is printed above its row was added to the transaction
  before it, and one under a centred title could end up in the date column.

## [0.3.0] - 2026-12-22

### Added
- A [live demo](https://fintrack-live-demo.vercel.app): the app as a public, read-only website with the made-up data.
  `fin demo --serve` runs it on your own computer. With a Dockerfile and [steps to put it online](docs/live-demo.md).

### Changed
- `fin demo` prints its sample reports with the browser, like `fin report`. Without one, it still makes the plainer PDF.
- `fin demo --reset` only deletes a demo. Before, `fin demo --reset --dir <folder>` deleted the data, statements and
  reports in any folder you named.

### Fixed
- `fin ask` and the Ask page: after a free-form query, code now writes the line above the table. The model wrote it
  before, and could contradict a right number ("No matching data was found"). For a single number the Ask page shows no
  table, so there the answer was lost. This also saves a call to the model.
- `fin ask --no-summary` showed nothing at all when the result was a single number.
- App: messages now appear in front of an open dialog. On a phone, the dialog covered them completely.
- App: the category picker offers "＋ Create" only when you typed a new name.
- `fin ui` no longer prints an error in its window when you open another page before the last one has loaded.
- `setup.sh` on an Intel Mac installs ready-made libraries. Before, it compiled one, which needs a Rust compiler.

## [0.2.0] - 2026-12-22

### Added
- Linux and macOS: `setup.sh` and a `./fin` launcher, with CI on Ubuntu and macOS as well as Windows.
- `fin report --basic` makes a plainer PDF on a computer without a browser.
- `fin doctor` shows which browser prints the PDFs, and `FINTRACK_BROWSER` accepts a command name.
- `evals/`: a reproducible eval of `fin ask` with an independent answer key and a text-to-SQL baseline.
- `fin ask` answers two figures at once ("my income and my spending"), compares any two periods ("Q3 with Q2") and
  lists several categories or payees separately, with their total.
- `fin ask` finds single payments ("my 3 largest payments in October", "when did I last pay rent") and takes an amount
  limit ("Swiggy orders over 500").
- New ways to write a period: `FY2025-26-Q1`, `last-week`, `last-30-days`, `2026-10-03` and `2026-01..2026-03`.

### Changed
- When no Edge, Chrome or Chromium is found, `fin report` and the app now say what to install.
  Before, they silently switched to the plainer layout.
- `fin ask` uses the free-form query, with the SQL shown, for questions its form has no field for, such as weekends,
  dates, exclusions and percentages. Before, it ignored that part of the question.
- Two payees in the `fin demo` data are spelled two ways, so "Possible duplicates" has something to show.
- The project moved to [md-aafaque/fintrack](https://github.com/md-aafaque/fintrack); links, package metadata and
  the license holder now say so.

### Fixed
- A finished month, quarter or year is now compared with the whole one before it, in the app, reports and `fin ask`.
  The last days of a longer period were left out: September was compared with 30 of August's 31 days.
- `fin ask`: "top 3 months" listed the first three months instead of the highest.
- `fin ask`: a period it couldn't read silently became all your data.
- `fin ask`: "and in September?" after a question about groceries no longer forgets the groceries.
- The app no longer underlines payee names in search boxes as spelling mistakes, and lines up names in Ask's
  tables on the left.

## [0.1.0] - 2026-11-19

First public release.

### Added
- Import of Kotak Mahindra Bank statements in PDF, Excel (`.xls`/`.xlsx`, including HTML-as-XLS) and CSV,
  with balance-chain verification, overlap-safe de-duplication and detection of missing statements.
- Categorisation: your per-transaction fixes, payee labels, self-transfer detection, ~35 built-in rules
  for Indian merchants, and optional one-time labelling of unknown payees by a local Ollama model.
- `fin ask`: plain-English questions turned into a structured query by the local model; numbers are
  always computed by code.
- Phone-friendly and A4 PDF reports for any period, including Indian financial years.
- Local web app (`fin ui`): overview, transactions with search syntax and filters, calendar, tags,
  payees and people balances, categories and rules, budgets, alerts, upcoming payments, undo.
- `fin demo`: a sample project built from synthetic statements.

[Unreleased]: https://github.com/md-aafaque/fintrack/compare/v0.4.0...main
[0.4.0]: https://github.com/md-aafaque/fintrack/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/md-aafaque/fintrack/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/md-aafaque/fintrack/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/md-aafaque/fintrack/releases/tag/v0.1.0
