#!/usr/bin/env bash
# One command: installs into .venv the first time, then starts the dashboard and API.
set -euo pipefail
cd "$(dirname "$0")"
[ -d .venv ] || python3 -m venv .venv
.venv/bin/python -c "import sys; sys.exit(sys.version_info < (3, 11))" || {
  echo "This needs Python 3.11 or newer. Install it, delete the .venv folder and run this again." >&2
  exit 1
}
[ -f .env ] || cp .env.example .env
# The mark holds the list that was installed, so a new version with new packages installs them.
if ! cmp -s requirements.lock .venv/.installed; then
  echo "Installing the packages. The first time takes a few minutes ..."
  .venv/bin/python -m pip install --quiet -r requirements.lock
  .venv/bin/python -m pip install --quiet --no-deps -e .
  cp requirements.lock .venv/.installed
fi
exec .venv/bin/python -m arthanetra "${@:-serve}"
