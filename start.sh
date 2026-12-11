#!/usr/bin/env bash
# Starts Amber (macOS / Linux). Safe to run again at any time.
#   ./start.sh            backend (http://localhost:8000) and frontend (http://localhost:5173) together
#   ./start.sh backend    only the backend
#   ./start.sh frontend   only the frontend
# Press Ctrl+C to stop everything this script started.
# For backend auto-reload while editing the code:  AMBER_RELOAD=1 ./start.sh backend
set -euo pipefail
cd "$(dirname "$0")"
ROOT="$(pwd)"
WHAT="${1:-all}"

say() { printf '[Amber] %s\n' "$*"; }
die() { printf '[Amber] x %s\n' "$*" >&2; exit 1; }

start_backend() {
  cd "$ROOT/backend"
  [ -x ".venv/bin/python" ] || die "First run ./setup.sh (it creates backend/.venv)."
  [ -f .env ] || cp .env.example .env
  .venv/bin/python -m app.preflight || exit 1
  say "Starting backend on http://localhost:8000"
  # --http h11 : pure-Python HTTP handling (same as the Windows script)
  # --reload is OFF by default (it restarts the server, and its job worker, on every file save).
  RELOAD=()
  [ "${AMBER_RELOAD:-}" = "1" ] && RELOAD=(--reload --reload-dir app)
  exec .venv/bin/python -m uvicorn app.main:app ${RELOAD[@]+"${RELOAD[@]}"} --http h11 --port 8000 --timeout-graceful-shutdown 3
}

start_frontend() {
  cd "$ROOT/frontend"
  command -v node >/dev/null 2>&1 || die "Node.js was not found. Install Node.js 20+ from nodejs.org."
  if [ ! -d node_modules/vite ]; then
    say "Installing frontend packages (this happens once)..."
    if [ -f package-lock.json ]; then npm ci --no-fund --no-audit || npm install --no-fund --no-audit; else npm install --no-fund --no-audit; fi
  fi
  node scripts/preflight.mjs || exit 1
  say "Starting the app on http://localhost:5173"
  exec npm run dev
}

case "$WHAT" in
  backend)  start_backend ;;
  frontend) start_frontend ;;
  all)
    PIDS=()
    cleanup() { say "Stopping..."; for p in "${PIDS[@]:-}"; do [ -n "$p" ] && kill "$p" 2>/dev/null || true; done; wait 2>/dev/null || true; }
    trap cleanup EXIT INT TERM
    ( start_backend ) & PIDS+=($!)
    ( start_frontend ) & PIDS+=($!)
    say "Open http://localhost:5173 and click 'Run the 3 demo jobs'.  Ctrl+C stops both."
    wait -n 2>/dev/null || wait
    ;;
  *) die "Usage: ./start.sh [backend|frontend]" ;;
esac
