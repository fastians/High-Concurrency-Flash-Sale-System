#!/usr/bin/env bash
# Create venv (if needed or broken), install deps, run Flash Sale app (from backend root)
set -e
cd "$(dirname "$0")/.."

# Recreate venv if missing or interpreter is broken (e.g. moved repo or different Python)
if [ ! -d .venv ] || ! .venv/bin/python3 -c "" 2>/dev/null; then
  rm -rf .venv
  python3 -m venv .venv
fi
.venv/bin/pip install -q -r requirements.txt
.venv/bin/python3 -m uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
