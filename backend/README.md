# Flash Sale System

A high-concurrency flash sale backend and dashboard: **100,000 users** try to buy **1,000 units** of one item in the same second. The system guarantees no overselling, stays up when the payment gateway is slow, and never double-charges on retries.

---

## What it does

- **Product catalog** — Browse items and see real-time availability.
- **Cart** — Transient cart state (no inventory reserved until checkout).
- **Checkout** — Atomic inventory reserve, order queued with an idempotency key, returns immediately (no wait for payment).
- **Order processing** — Background workers process the queue: simulate payment (~95% success), confirm or release inventory.
- **Dashboard** — Single-page UI at **http://localhost:8000**: challenge & requirements, **Run simulation (100k requests)**, **Reset**, live metrics (stock, requests, accepted/rejected, payments processed, confirmed/failed, revenue), proof line (“No oversell”), and **Test cases** with green **Run test** buttons (consistency, idempotency, availability, queue resilience). Run button re-enables when the queue is empty or after Reset.

---

## Project structure

Backend lives in **backend/**; run all commands from the backend directory.

```
backend/
├── app/                       # Application package (Python)
│   ├── main.py                # FastAPI app, all routes
│   ├── database.py            # PostgreSQL or SQLite
│   ├── redis_client.py        # Redis or in-memory
│   ├── idempotency.py         # Idempotency check and store
│   ├── queue_worker.py        # Background workers (4x)
│   └── simulator.py           # Load test: 100k POST /orders
├── docs/                      # SYSTEM_DESIGN, API_REFERENCE, REQUIREMENTS_AND_TESTING
├── scripts/
│   ├── run.sh                 # Venv + uvicorn app.main:app (from backend root)
│   ├── run-with-docker.sh     # Postgres + Redis + backend in Docker
│   ├── simulate.sh
│   └── test.sh
├── tests/                     # Non-functional tests (consistency, idempotency, etc.)
├── requirements.txt
├── Dockerfile
├── docker-compose.yml         # Postgres + Redis
├── .env
└── README.md
```

Optional **frontend/** (React/Vite) may live alongside **backend/** at repo root.

---

## Quick start

### 1. Backend (no Docker)

Uses **SQLite** and in-memory “Redis” by default. No Postgres or Redis required.

```bash
cd backend
./scripts/run.sh
```
(Installs deps from `requirements.txt` into `.venv` if needed.)
Or manually from **backend**: `uvicorn app.main:app --reload --host 0.0.0.0 --port 8000`.

- **Dashboard:** **http://localhost:8000** — single-page UI with the challenge, requirements, **Run simulation (100k requests)**, **Reset**, live metrics (stock, total requests, accepted/rejected, payments processed, confirmed/failed, revenue), sale status, and **Test cases** (click **Run test** on each row to run consistency, idempotency, availability, queue-resilience tests). Proof line shows “No oversell” when the run completes. Link to design docs in the footer.
- **API docs:** http://localhost:8000/docs

### 2. Optional: React frontend

With the backend running, you can use the separate React app:

```bash
cd frontend
npm install
npm run dev
```

Open http://localhost:5173 — proxies API to the backend. The main demo experience is at http://localhost:8000 (no npm required).

---

## Run with Docker (PostgreSQL + Redis)

1. In `.env`, comment out the no-Docker lines and set:

   ```
   DATABASE_URL=postgresql://flashsale:flashsale@localhost:5432/flashsale
   REDIS_URL=redis://localhost:6379
   ```

   (Remove or set `USE_SQLITE=0` if present.)

2. Start Postgres and Redis:

   ```bash
   docker-compose up -d
   ```

3. Start the backend (same as above, from **backend**):

   ```bash
   ./scripts/run.sh
   ```

---

## How to test and show

Use this to run the system and demonstrate it (e.g. for tester).

| Step | What to do |
|------|------------|
| 1. Start backend | From **backend** directory: `./scripts/run.sh` (or `uvicorn app.main:app --reload`). |
| 2. Open dashboard | Go to **http://localhost:8000/** — you see the challenge, requirements, **Run simulation** / **Reset**, and **Test cases** (green **Run test** buttons). |
| 3. Show system in action | Click **Run simulation (100k requests)**. Watch stock, requests, payments processed, confirmed/failed, and revenue update; when the queue drains, the message shows “Sale finished” and the green proof line shows “No oversell”. The Run button re-enables when the sale is complete (or click **Reset** to clear and run again). |
| 4. Show test cases | On the same page, in the **Test cases** section, click **Run test** on each row: (1) Strict consistency, (2) Idempotency, (3) High availability, (4) Queue resilience. Each shows ✓ Pass or ✗ Fail with a message. |
| 5. Full automated suite | With the backend running, in another terminal run **`./scripts/test.sh`** from the backend directory. This runs pytest (100k consistency, idempotency, availability, queue resilience). |

The dashboard at http://localhost:8000/ has a **How to test and show** section at the bottom with the same steps.

---

## DB, Redis, simulate & test (one place)

| Goal | How |
|------|-----|
| **Use real DB + Redis** | **Option A (all in Docker):** `./scripts/run-with-docker.sh` — starts Postgres + Redis + Backend in containers. |
| | **Option B (Docker only DB/Redis):** In `.env` set `DATABASE_URL=postgresql://...` and `REDIS_URL=redis://...`, then `docker compose up -d` (postgres + redis), then from **backend** `./scripts/run.sh` (backend on host). |
| **Simulate** (100k users, 1k stock) | Backend must be running. Then: **`./scripts/simulate.sh`** or `curl -X POST http://localhost:8000/simulate -H "Content-Type: application/json" -d '{"total_users": 100000}'`. Or open http://localhost:8000 and click **Run simulation (100k requests)**. |
| **Run tests** | Backend must be running. Then: **`./scripts/test.sh`** or `.venv/bin/python -m pytest tests/test_nonfunctional.py -v`. |

**Quick “full stack + simulate + test” (Docker):** run from **backend**:

```bash
./scripts/run-with-docker.sh   # starts DB + Redis + backend
./scripts/simulate.sh          # fire 100k requests
./scripts/test.sh              # run non-functional tests (optional)
```

Use `FLASH_SALE_BASE_URL` if the API is not on `http://localhost:8000` (e.g. `FLASH_SALE_BASE_URL=http://localhost:8000 ./scripts/simulate.sh`).

---

## Configuration (`.env`)

| Variable        | Description |
|----------------|-------------|
| `USE_SQLITE`   | `1` = use SQLite (no Docker). Omit or `0` when using Postgres. |
| `DATABASE_URL` | Postgres URL, or `sqlite:///flash_sale.db` for SQLite. |
| `REDIS_URL`    | Redis URL, or `memory` for in-memory (no Docker). |
| `ITEM_PRICE`   | Price per unit (default `100`). |
| `TOTAL_STOCK`  | Initial stock (default `1000`). |
| `PAYMENT_FAILURE_RATE` | Random payment failure rate 0–1 (default `0` = 0% failure). Set e.g. `0.05` for 5% failures. |
| `PAYMENT_SIMULATE_TIMEOUT` | `1` = workers pause at payment step until released (for availability test). |

---

## What it demonstrates

- **Strict inventory** — Redis atomic DECR (with compensate if &lt; 0) as the gate; DB as source of truth. Exactly-once deduction, no overselling.
- **High availability** — Checkout returns 202 after reserve + enqueue; payment runs in workers. Storefront stays up when the payment gateway is slow.
- **Idempotency** — Every checkout uses an idempotency key; retries never charge twice.
- **Async order processing** — Queue + 4 background workers; payment and fulfillment decoupled from the request path.
- **Reserve-then-confirm** — Reserve at checkout, confirm or release in the worker after payment success/failure.

---

## Architecture (simplified)

```
100K requests → POST /orders
                    ↓
              Idempotency check
                    ↓
              Redis DECR (inventory gate)
                    ↓
         ┌─────────┴─────────┐
         │ 99K → 409 sold out
         │ 1K  → 202 Accepted
         └─────────┬─────────┘
                   ↓
         Order created in DB, pushed to queue
                   ↓
         Workers pop queue → payment → confirm or release inventory
```

---

## Documentation

Index: **[docs/README.md](docs/README.md)**.

- **[SYSTEM_DESIGN.md](docs/SYSTEM_DESIGN.md)** — Main design: objective, requirements, architecture, design decisions, data flow.
- **[API_REFERENCE.md](docs/API_REFERENCE.md)** — API contract: products, cart, orders, stats, simulate, reset, demo scenarios, **admin** (pause/resume workers), **test** (payment hold, stop/start workers).
- **[REQUIREMENTS_AND_TESTING.md](docs/REQUIREMENTS_AND_TESTING.md)** — Requirement → implementation mapping and how to verify (no oversell, HA, idempotency).
- **OpenAPI** — http://localhost:8000/docs (Swagger) and http://localhost:8000/redoc when the backend is running.

## Testing that we solve the challenge

1. **No oversell / strict consistency:** Start backend → open http://localhost:8000 → **Reset** → **Run simulation (100k requests)**. When the sale finishes, the dashboard shows “Sale finished” and the proof line “No oversell”; or check `GET /stats`: `db_stock` ≥ 0 and `confirmed_orders` ≤ 1000.
2. **Idempotency:** Send the same `POST /orders` twice (same `idempotency_key`). Second response is the stored result; no second charge or duplicate order. Or click **Run test** on the Idempotency row in the dashboard.
3. **High availability:** Checkout returns 202 immediately after reserve + enqueue; payment runs in workers. Storefront stays up if payment is slow.

Full checklist and test steps: **[docs/REQUIREMENTS_AND_TESTING.md](docs/REQUIREMENTS_AND_TESTING.md)**.

### Non-functional tests (automated proofs)

With the **backend running** (and optional Docker for Postgres/Redis):

```bash
./scripts/test.sh
```
Or: `.venv/bin/pip install -r requirements.txt` then `pytest tests/test_nonfunctional.py -v`.

Optional: use Postgres + Redis for full parity (`docker-compose up -d`, set `.env`).

| Test | Proves | Assertions |
|------|--------|------------|
| **#1 Consistency** | Stock never goes to -1 | Fire 100K requests → `confirmed_orders` ≤ 1000, `db_stock` ≥ 0 |
| **#2 Idempotency** | Retry never double-charges | Same key 3× concurrently → 1 order, 1 charge |
| **#3 Availability** | Payment failure doesn’t kill the store | Simulate payment hold → GET /products 200, POST /orders accepts → queue drains when released |
| **#4 Queue resilience** | No orders lost under load | Stop workers → queue 50 orders → restart workers → all 50 process, no duplicates |

Set `FLASH_SALE_BASE_URL` if the API is not at `http://localhost:8000`.

---

## Why are payments failing?

By default **0%** of payments fail (`PAYMENT_FAILURE_RATE` is unset or `0`). If you see many "Failed (payment)" or no revenue:

1. **Startup log:** When the backend starts, the worker logs e.g. `payment failure rate=0%`. If you see a higher percentage, set `PAYMENT_FAILURE_RATE=0` in `.env` (or unset it).
2. **Check env:** Ensure `.env` does not set `PAYMENT_FAILURE_RATE` (or set it to `0`). If set to e.g. `0.05`, 5% of orders will randomly fail payment.
3. **Reset before each run:** Click **Reset** before **Run simulation** so DB and Redis stock are 1000. Otherwise workers may mark orders as failed (sold out) when DB stock is 0.
4. **Backend logs:** If the worker hits an error (DB, Redis, idempotency), it logs `[worker] process_order failed order_id=...` and marks the order failed. Check the terminal where you ran `./scripts/run.sh` for exceptions.

---

## Tech stack

| Layer       | Without Docker        | With Docker        |
|-------------|------------------------|--------------------|
| Backend     | Python 3.11+ / FastAPI | same               |
| Database    | SQLite (single file; safe for dev/demo) | PostgreSQL 15      |
| Cache/queue | In-memory              | Redis 7            |
| Dashboard   | Single-page HTML at `GET /` (no build) | same |
| Frontend (optional) | React 18, Vite, Chart.js in `frontend/` | same |

---

## Build frontend for production

```bash
cd frontend
npm run build
```

Output is in `frontend/dist/`. Serve it with any static host or point your backend at it if you add static file serving.
