# Security policy

fintrack handles bank statements, so security reports are taken seriously.

## Reporting a vulnerability

Please **don't open a public issue**. Report it privately through GitHub's
[private vulnerability reporting](https://github.com/md-aafaque/fintrack/security/advisories/new)
("Security" tab → "Report a vulnerability"). Include steps to reproduce, and never include
real financial data.

You should get a reply within a week.

## Scope

Things worth reporting include:

- the local web server (`fin ui`) accepting requests it shouldn't: from other websites (CSRF),
  through DNS rebinding, or without the access token in `--phone` mode;
- anything that sends data off the computer other than to Ollama on `127.0.0.1`;
- the live demo (`fin demo --serve`) showing anything but the made-up data, or letting a visitor change something;
- `fin sql` / `fin ask` running anything other than read-only queries;
- crafted statement files that execute code or write outside the project folder.

## Design notes

- `fin ui` binds to `127.0.0.1` only. `--phone` binds to the local network and requires a
  random secret token in the link.
- `fin demo --serve` is public on purpose: no token, every network interface. It has its own request handler,
  serves only a folder that `fin demo` built and nobody changed, and refuses every write
  ([details](docs/live-demo.md#what-makes-it-safe-to-publish)).
- PDF passwords are never stored.
- All data stays in plain files in the project folder; protecting that folder (disk encryption,
  backups) is up to you.
