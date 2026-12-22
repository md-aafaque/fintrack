# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added
- Linux and macOS: `setup.sh` and a `./fin` launcher, with CI on Ubuntu and macOS as well as Windows.
- `fin report --basic` makes a plainer PDF on a computer without a browser.
- `fin doctor` shows which browser prints the PDFs, and `FINTRACK_BROWSER` accepts a command name.
- `evals/`: a reproducible eval of `fin ask` with an independent answer key and a text-to-SQL baseline.

### Changed
- When no Edge, Chrome or Chromium is found, `fin report` and the app now say what to install.
  Before, they silently switched to the plainer layout.
- The project moved to [md-aafaque/fintrack](https://github.com/md-aafaque/fintrack); links, package metadata and
  the license holder now say so.

### Fixed
- A finished month, quarter or year is now compared with the whole one before it, in the app, reports and `fin ask`.
  The last days of a longer period were left out: September was compared with 30 of August's 31 days.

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

[0.1.0]: https://github.com/md-aafaque/fintrack/releases/tag/v0.1.0
