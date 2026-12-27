#!/usr/bin/env bash
# Sets up on first run, then starts the backend for development on port 8000. Ctrl+C stops it.
set -e
cd "$(dirname "$0")"
[ -d .venv ] || { python3 -m venv .venv && .venv/bin/pip install -q -r requirements.txt; }
exec .venv/bin/uvicorn app.main:app --reload --reload-dir app --port 8000 --timeout-graceful-shutdown 3
