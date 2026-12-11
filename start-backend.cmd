@echo off
rem Starts the Amber backend from anywhere. Safe to run again at any time.
rem %~dp0 = the folder this script is in (the project root), so paths always work.
cd /d "%~dp0backend"

rem --- First-time setup: create the Python environment if it doesn't exist ---
if not exist ".venv\Scripts\python.exe" (
  echo [Amber] ~ First-time setup: creating the Python environment...
  python -m venv .venv || (
    echo [Amber] x Python was not found. Install Python 3.12+ from python.org and tick "Add to PATH".
    exit /b 1
  )
  ".venv\Scripts\python.exe" -m pip install -q --disable-pip-version-check -r requirements.txt || (
    echo [Amber] x Installing packages failed. Check your internet connection and try again.
    exit /b 1
  )
)

rem --- Pre-start checks (packages, blocked DLLs, port 8000, AI setup) ---
".venv\Scripts\python.exe" -m app.preflight || exit /b 1

echo [Amber] Starting backend on http://localhost:8000  (press Ctrl+C to stop)
rem --http h11      : pure-Python HTTP handling (no compiled speed-up to be blocked)
rem Auto-reload is OFF: it restarts the server (and its job worker) on every file save and can interrupt a running job.
rem For development, add:  --reload --reload-dir app     (right after "app.main:app")
".venv\Scripts\python.exe" -m uvicorn app.main:app --http h11 --port 8000 --timeout-graceful-shutdown 3
