# Flash Sale System

High-concurrency flash sale: **100,000 users**, **1,000 items**, same second. Interview demo that proves no overselling, idempotency, high availability, and queue resilience.

---

## Run (3 commands)

**Option A — No Docker (SQLite + in-memory Redis)**

```bash
cd backend
./scripts/run.sh
```

Then open **http://localhost:8000** and click **Run simulation (100k requests)**.

**Option B — With Docker (PostgreSQL + Redis)**

```bash
cd backend
docker compose up -d
# In .env set DATABASE_URL and REDIS_URL (see backend/README.md), then:
./scripts/run.sh
```

Open **http://localhost:8000** and click **Run simulation**.

---

## What it proves

| Proof | How to run |
|-------|------------|
| **Consistency** — stock never goes negative under 100K load | Run simulation → dashboard shows “No oversell”; or `pytest tests/test_consistency.py` (from backend). |
| **Idempotency** — same request 10× = 1 charge | Same `idempotency_key` returns stored result; or `pytest tests/test_idempotency.py`. |
| **Availability** — payment failure doesn’t kill storefront | Checkout returns 202; workers process async; or `pytest tests/test_availability.py`. |
| **Resilience** — queue survives worker pause/restart | `pytest tests/test_queue.py` or dashboard **Run test** on Queue resilience. |

---

## What it demonstrates

- **Redis atomic DECR** as inventory gate (no overselling; compensate on negative).
- **Queue-based order processing** — storefront stays fast; 4 async workers process orders.
- **Idempotency keys** — retries never double-charge.
- **Two-phase confirmation** — Redis gate then DB source of truth; worker confirms or releases inventory.

---

## Docs and layout

| Where | What |
|-------|------|
| **[backend/README.md](backend/README.md)** | How to run, config (`.env`), test steps, “why are payments failing?”, tech stack. |
| **backend/docs/** | [SYSTEM_DESIGN.md](backend/docs/SYSTEM_DESIGN.md), [API_REFERENCE.md](backend/docs/API_REFERENCE.md), [REQUIREMENTS_AND_TESTING.md](backend/docs/REQUIREMENTS_AND_TESTING.md). |
| **[docs/README.md](docs/README.md)** | High-level design (ARCHITECTURE, DECISIONS, IDEMPOTENCY, SQS_JOB_DESIGN). |
| **Dashboard** | http://localhost:8000 — Run simulation, Reset, Test cases (Run test buttons), live metrics. |
| **API docs** | http://localhost:8000/docs (Swagger), http://localhost:8000/redoc (ReDoc). |

---

## For tester

- **Run the demo:** From **backend**, run `./scripts/run.sh`, open http://localhost:8000, click **Run simulation (100k requests)** and **Run test** on each test case.
- **Requirement → code:** See **backend/docs/REQUIREMENTS_AND_TESTING.md** (table mapping FR/NFR to file and route).
- **Design decisions:** See **backend/docs/SYSTEM_DESIGN.md** (§4) and **docs/DECISIONS.md**.

Build instructions for AI agents: **[CLAUDE.md](CLAUDE.md)**.
