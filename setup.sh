#!/bin/sh
# One-time setup on Linux and macOS (Windows uses setup.bat): creates a Python environment in .venv
# and installs fintrack into it. To use a particular Python:  PYTHON=python3.12 ./setup.sh
set -eu
cd "$(dirname "$0")"
PYTHON=${PYTHON:-python3}

if ! command -v "$PYTHON" >/dev/null 2>&1; then
  echo "$PYTHON was not found. Install Python 3.11 or newer first." >&2
  exit 1
fi
if ! "$PYTHON" -c 'import sys; sys.exit(sys.version_info < (3, 11))'; then
  echo "fintrack needs Python 3.11 or newer, and $PYTHON is $("$PYTHON" -V 2>&1)." >&2
  echo "Install a newer one and run:  PYTHON=python3.12 ./setup.sh" >&2
  exit 1
fi

# asks for pip, not just python: on Debian/Ubuntu without python3-venv a first try leaves half an environment
if ! .venv/bin/python -m pip --version >/dev/null 2>&1; then
  echo "Creating a Python environment in .venv ..."
  "$PYTHON" -m venv .venv
fi
echo "Installing fintrack and its libraries ..."
.venv/bin/python -m pip install --upgrade pip --quiet
# ready-made packages, even if a newer version exists only as source: the newest cryptography would
# need a Rust compiler on an Intel Mac
.venv/bin/python -m pip install -e ".[dev]" --prefer-binary --quiet
.venv/bin/python -m fintrack --project . init
echo
echo "Setup complete. Try it with fake data:  ./fin demo"
echo "Or drop your bank and card statements into the inbox folder and run:  ./fin import"
