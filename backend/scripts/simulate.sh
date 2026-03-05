#!/usr/bin/env bash
# Trigger the 100k-request flash sale simulation (backend must be running)
set -e
BASE="${FLASH_SALE_BASE_URL:-http://localhost:8000}"
echo "Triggering simulation (100_000 users) at $BASE ..."
curl -s -X POST "$BASE/simulate" \
  -H "Content-Type: application/json" \
  -d '{"total_users": 100000}' | python3 -m json.tool
echo ""
echo "Watch progress: curl -s $BASE/stats | python3 -m json.tool"
