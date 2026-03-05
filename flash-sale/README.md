# Flash Sale System

High-concurrency flash sale: 100,000 users, 1,000 items, same second.

## Run without Docker (SQLite + in-memory Redis)

```bash
cd flash-sale
pip install -r requirements.txt
uvicorn backend.main:app --reload
```

Uses `.env` with `USE_SQLITE=1` and `REDIS_URL=memory` so no Postgres or Redis is required. Open http://localhost:8000 and click **START SALE**.

## Run with Docker (PostgreSQL + Redis)

In `.env` set `DATABASE_URL=postgresql://...`, `REDIS_URL=redis://...` and remove or set `USE_SQLITE=0`.

```bash
docker-compose up -d
pip install -r requirements.txt
uvicorn backend.main:app --reload
```

## What it demonstrates

- **Redis atomic DECR** as inventory gate (no overselling)
- **Queue-based order processing** (storefront stays fast)
- **Idempotency keys** (no double charges on retry)
- **Two-phase confirmation** (Redis gate + DB source of truth)
- **4 concurrent async workers** processing orders

## Architecture

```
100K requests → Redis DECR gate → 99K rejected instantly
                               → 1K pushed to queue
                               → Workers process async
                               → DB updated as source of truth
```

## Tech stack

- **Backend**: Python 3.11+ with FastAPI
- **Database**: PostgreSQL (Docker)
- **Cache / Queue**: Redis (Docker)
- **Frontend**: Single `index.html` (vanilla JS + Chart.js)
