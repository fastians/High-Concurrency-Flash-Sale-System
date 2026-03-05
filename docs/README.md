# Flash Sale Design Docs

Documentation for the **High-Concurrency Flash Sale** challenge: **100,000 users try to buy 1,000 units** of a high-demand item **at the same second**.

---

## Start with the challenge

**[dev_docs/objective.txt](dev_docs/objective.txt)** — Functional and non-functional requirements (catalog, cart, inventory, orders; strict consistency, high availability, idempotency).

---

## Doc flow (target architecture)

| Document | Purpose |
|----------|---------|
| **[ARCHITECTURE.md](ARCHITECTURE.md)** | System architecture: components (Edge, Storefront, Inventory, Order, Cart, Payment Worker), data flow, and how each part maps to the challenge requirements. |
| **[DECISIONS.md](DECISIONS.md)** | Architecture Decision Records (Redis for inventory, separate SQS queues, idempotency, async 202, rate limiting at edge). |
| **[IDEMPOTENCY.md](IDEMPOTENCY.md)** | Idempotency design: client key, DB unique constraint, SQS dedup, Stripe idempotency — so retries never double-charge. |
| **[SQS_JOB_DESIGN.md](SQS_JOB_DESIGN.md)** | Payment (and fulfillment) job queues: FIFO, visibility timeout, DLQ, batch processing, auto-scaling. |

---

## Runnable demo

The **backend** in `backend/` implements the same principles with PostgreSQL (or SQLite), Redis (or in-memory), and in-process async workers. See **`backend/docs/`** for:

- Design and requirement traceability: `backend/docs/SYSTEM_DESIGN.md`, `backend/docs/REQUIREMENTS_AND_TESTING.md`
- API reference: `backend/docs/API_REFERENCE.md`
- How to run and prove behavior: `backend/README.md`, dashboard at http://localhost:8000
