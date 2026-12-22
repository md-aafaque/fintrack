# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Changed
- The project moved to [md-aafaque/fintrack](https://github.com/md-aafaque/fintrack); links, package metadata and
  the license holder now say so.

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
