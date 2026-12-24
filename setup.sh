#!/usr/bin/env bash
# One-time setup: Python venv + backend deps, frontend npm deps.
set -euo pipefail
cd "$(dirname "$0")"

echo "── Backend (Python) ──"
cd backend
# The pinned packages are for Python 3.13: use it when it is there and runs.
PYTHON=python3
if python3.13 -c "" 2>/dev/null; then PYTHON=python3.13; fi
if ! "$PYTHON" -c "import sys; sys.exit(sys.version_info[:2] != (3, 13))"; then
  echo "Note: this uses $("$PYTHON" --version); the app is tested on Python 3.13." >&2
fi
"$PYTHON" -m venv .venv
.venv/bin/pip install --upgrade pip -q
.venv/bin/pip install -r requirements.lock
cd ..

echo "── Frontend (Node) ──"
cd frontend
npm ci
cd ..

echo
echo "Setup complete. Start the app with: ./run.sh"
