#!/usr/bin/env bash
# Runs the automated test suite (macOS / Linux). Uses a temporary database; your demo data is not touched.
cd "$(dirname "$0")/backend" || exit 1
exec .venv/bin/python -m pytest -v "$@"
