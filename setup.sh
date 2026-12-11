#!/usr/bin/env bash
# ONE command after cloning (macOS / Linux): Python environment + packages, backend/.env, frontend packages.
# Safe to run again. Then: ./start.sh   (backend + frontend).  Tests: ./run-tests.sh
# Uses uv when it is installed (fast); otherwise python -m venv + pip.
set -euo pipefail
cd "$(dirname "$0")"
ROOT="$(pwd)"

say() { printf '[Amber] %s\n' "$*"; }
die() { printf '[Amber] x %s\n' "$*" >&2; exit 1; }

# --- Python 3.12+ ---
PY=""
for c in python3.13 python3.12 python3 python; do
  if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(sys.version_info < (3, 12))' >/dev/null 2>&1; then
    PY="$c"; break
  fi
done
[ -n "$PY" ] || die "Python 3.12 or newer was not found. Install it (python.org, brew install python@3.12, or your package manager)."
command -v node >/dev/null 2>&1 || die "Node.js was not found. Install Node.js 20+ from nodejs.org, then open a NEW terminal."
command -v npm >/dev/null 2>&1 || die "npm was not found. It comes with Node.js 20+."

say "1/3 Python environment and packages (backend/.venv)..."
cd "$ROOT/backend"
if command -v uv >/dev/null 2>&1; then
  say "    using uv"
  [ -x ".venv/bin/python" ] || uv venv --python 3.12 .venv 2>/dev/null || uv venv .venv
  uv pip install --python .venv/bin/python -r requirements.txt -r requirements-dev.txt -c constraints.txt \
    || die "Installing Python packages failed. Check your internet connection and try again."
else
  say "    uv not found, using python -m venv + pip (install uv for a faster setup: https://docs.astral.sh/uv/)"
  [ -x ".venv/bin/python" ] || "$PY" -m venv .venv || die "Could not create backend/.venv"
  .venv/bin/python -m pip install -q --disable-pip-version-check -r requirements.txt -r requirements-dev.txt -c constraints.txt \
    || die "Installing Python packages failed. Check your internet connection and try again."
fi
if [ ! -f .env ]; then
  cp .env.example .env
  say "    created backend/.env - add an AI key there if you have one; without it Amber uses its rules"
fi

say "2/3 Frontend packages..."
cd "$ROOT/frontend"
# package-lock.json is the lockfile this project uses, so npm (not pnpm or yarn) keeps it consistent
if [ -f package-lock.json ]; then
  npm ci --no-fund --no-audit --loglevel=error || npm install --no-fund --no-audit --loglevel=error \
    || die "npm install failed. Check your internet connection and try again."
else
  npm install --no-fund --no-audit --loglevel=error || die "npm install failed."
fi

say "3/3 Done. Checking the installation..."
cd "$ROOT/backend"
.venv/bin/python -m app.demo_cli --doctor || true
say "  Try it with no key:  cd backend && .venv/bin/python -m app.demo_cli"
say "  Start the app:       ./start.sh        then open http://localhost:5173"
say "  Tests:               cd backend && .venv/bin/python -m pytest"
