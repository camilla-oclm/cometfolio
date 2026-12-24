#!/usr/bin/env bash
# Start Cometfolio for development: FastAPI backend on :8000, React frontend on :5173.
# First run: ./setup.sh
set -euo pipefail
cd "$(dirname "$0")"

if [[ ! -d backend/.venv || ! -d frontend/node_modules ]]; then
  echo "Dependencies missing — run ./setup.sh first." >&2
  exit 1
fi

cleanup() {
  # "kill 0" signals this script too: drop the trap first, or it runs again
  # from inside itself, over and over.
  trap - INT
  trap '' TERM
  echo
  echo "Shutting down…"
  kill 0 2>/dev/null
  wait
  exit 130  # or a stop during startup would go on to start the frontend
}
trap cleanup INT TERM

# The backend answers only these Host names (port ignored), so a web page
# whose name is pointed at 127.0.0.1 (DNS rebinding) cannot read the dev
# database. A value already set is kept; an empty one allows any host.
export PORTFOLIO_ALLOWED_HOSTS="${PORTFOLIO_ALLOWED_HOSTS-127.0.0.1,localhost}"
(cd backend && .venv/bin/uvicorn app.main:app --port 8000 --reload) &

# Wait until the API answers before starting the frontend, so the dev
# proxy never fires at a port that isn't listening yet (max ~30s).
printf "Waiting for backend"
for _ in $(seq 1 100); do
  if curl -sf http://127.0.0.1:8000/api/health > /dev/null 2>&1; then
    echo " — ready."
    break
  fi
  printf "."
  sleep 0.3
done

(cd frontend && npm run dev) &

echo
echo "  Backend  → http://127.0.0.1:8000  (API docs: http://127.0.0.1:8000/docs)"
echo "  Frontend → http://127.0.0.1:5173"
echo
echo "Press Ctrl+C to stop both."
wait
