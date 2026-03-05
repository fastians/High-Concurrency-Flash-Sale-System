#!/usr/bin/env bash
# Start DB + Redis + Backend in Docker. Then you can simulate and run tests.
set -e
cd "$(dirname "$0")/.."
echo "Starting Postgres + Redis + Backend (Docker)..."
docker compose up -d
echo ""
echo "Waiting for backend to be ready..."
for i in {1..30}; do
  if curl -s -o /dev/null -w "%{http_code}" http://localhost:8000/stats 2>/dev/null | grep -q 200; then
    echo "Backend is up at http://localhost:8000"
    echo ""
    echo "Simulate (100k requests):  ./scripts/simulate.sh"
    echo "Run tests:                ./scripts/test.sh"
    echo "API docs:                 http://localhost:8000/docs"
    echo "Logs:                     docker compose logs -f backend"
    exit 0
  fi
  sleep 1
done
echo "Backend did not respond in time. Check: docker compose logs backend"
exit 1
