#!/usr/bin/env bash
# Run non-functional tests (backend must be running at FLASH_SALE_BASE_URL or localhost:8000)
set -e
cd "$(dirname "$0")/.."
if [ ! -d .venv ]; then
  python3 -m venv .venv
fi
.venv/bin/pip install -q -r requirements.txt
.venv/bin/python -m pytest tests/test_nonfunctional.py -v "$@"
