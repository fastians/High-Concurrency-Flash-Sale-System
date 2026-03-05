# System Architecture

This document describes the target architecture for the **High-Concurrency Flash Sale** challenge: **100,000 users try to buy 1,000 units** of a high-demand item **at the same second**. Requirements are spelled out in [dev_docs/objective.txt](dev_docs/objective.txt). Each layer below is designed to meet the functional and non-functional requirements from that challenge.

| Challenge requirement | How this architecture addresses it |
|-----------------------|------------------------------------|
| **Strict consistency** (no oversell) | Inventory Service: Redis atomic DECR + rollback if &lt; 0; Postgres as source of truth. |
| **High availability** (storefront up when payment lags) | Async order acceptance: API returns 202 and enqueues payment; storefront never blocks on payment gateway. See [DECISIONS.md](DECISIONS.md) ADR-004. |
| **Idempotency** (no double charge) | Client key, DB unique constraint, SQS dedup, Stripe idempotency. See [IDEMPOTENCY.md](IDEMPOTENCY.md). |
| **Product catalog / real-time availability** | Storefront + Redis for stock; catalog from MongoDB (or DB). |
| **Cart (transient)** | Cart Service in Redis with TTL. |
| **Order processing / payments** | Order Service + SQS payment queue + Payment Worker. See [SQS_JOB_DESIGN.md](SQS_JOB_DESIGN.md). |

**Runnable demo:** The backend in `backend/` implements these principles with PostgreSQL (or SQLite), Redis (or in-memory), and in-process async workers instead of SQS/Stripe. See `backend/docs/` for design and tests.

---

## Component Responsibilities

### 1. Edge Layer

**CDN (CloudFront)**
- Caches product catalog pages and static assets
- Flash sale product pages served from cache — no origin hit for browsing traffic
- Cache invalidated when sale goes live

**Rate Limiter (Redis token bucket)**
- 5 req/s per authenticated user
- 10 req/s per IP for unauthenticated
- Shared state across all API nodes via Redis
- Returns `429` with `Retry-After` header before request hits application layer

**WAF**
- Blocks known bot signatures during flash sale events
- Geo-restriction available if sale is region-specific

---

### 2. Storefront Service

Handles product browsing and availability checks. Read-heavy, stateless.

```
GET /products/{id}          → Product details from MongoDB (cached in Redis 60s)
GET /products/{id}/stock    → Inventory count from Redis (real-time)
```

**MongoDB is appropriate here.** Product data is:
- Rich, variable-schema (specs, images, variants differ per product)
- Read-heavy (many reads, rare writes)
- Not a counter — no atomic decrement needed

This is distinct from the inventory counter, which lives in Redis.

---

### 3. Inventory Service

The most critical service. Handles atomic reservation under extreme concurrency.

```
POST /inventory/{product_id}/reserve    → Atomic DECR, returns reservation token
POST /inventory/{product_id}/release    → INCR on failed payment
```

**Reservation flow:**

```
1. DECR inventory:{product_id} in Redis
2. If result < 0:
   INCR inventory:{product_id}  ← roll back
   return 409 Sold Out
3. If result >= 0:
   Write reservation to Postgres (async, non-blocking)
   Return reservation_token (signed JWT, 10min TTL)
```

**Inventory sync:**
- Redis is the hot counter (fast, atomic)
- Postgres is the source of truth (durable)
- On service startup: `SET inventory:{product_id} {postgres_count}`
- Every 60s: verify Redis matches Postgres, alert on drift

---

### 4. Order Service

Owns the order lifecycle from creation through fulfillment.

```
POST /orders              → Create order (validate cart, reserve inventory, enqueue payment)
GET  /orders/{id}         → Order status
POST /orders/{id}/cancel  → Cancel and release inventory
```

**Order state machine:**

```
CREATED
    │
    ▼
INVENTORY_RESERVED
    │
    ▼
PENDING_PAYMENT ──► PAYMENT_FAILED ──► CANCELLED (inventory released)
    │
    ▼
PAYMENT_SUCCEEDED
    │
    ▼
FULFILLMENT_QUEUED
    │
    ▼
SHIPPED
    │
    ▼
DELIVERED
```

Each state transition is written to Postgres with a timestamp. Every transition is an append (we never overwrite history).

---

### 5. Cart Service

Manages transient cart state. Deliberately simple.

```
GET    /cart/{user_id}              → Get cart contents
PUT    /cart/{user_id}/items        → Add/update item
DELETE /cart/{user_id}/items/{id}   → Remove item
DELETE /cart/{user_id}              → Clear cart
```

- Stored in Redis with 24-hour TTL
- No database persistence — carts are temporary
- Cart is validated at checkout time (not during browsing)
- Lost cart on Redis failure is acceptable (user re-adds items)

---

### 6. Payment Worker

Async consumer. Processes `payment_jobs.fifo` queue.

```python
# Pseudo-code — see src/queue/payment_worker.py
while True:
    jobs = sqs.receive(queue=PAYMENT_QUEUE, batch=10)
    results = await gather(*[process_payment(job) for job in jobs])
    sqs.delete_batch(successful_jobs)
```

On success: update order to `PAYMENT_SUCCEEDED`, enqueue fulfillment job  
On failure: update order to `PAYMENT_FAILED`, release inventory, notify customer  
On 3rd failure: message moves to DLQ, alert fires, manual review required

---

## Data Flow: Flash Sale Purchase (Happy Path)

```
User clicks "Buy"
        │
        ▼
Rate limiter checks token bucket ──► 429 if exceeded
        │
        ▼
API validates cart (product exists, price matches)
        │
        ▼
Inventory Service: Redis DECR ──► 409 if sold out
        │
        ▼
Order Service: INSERT order (idempotency_key UNIQUE)
        │
        ▼
SQS: enqueue payment_job (dedup ID = order_id)
        │
        ▼
Return 202 to user: "Order confirmed"
        │
        ▼ (async, seconds later)
Payment Worker: call Stripe (idempotency_key = order_id)
        │
        ▼
Update order to PAYMENT_SUCCEEDED
        │
        ▼
Enqueue fulfillment_job
        │
        ▼
Notify user: "Payment confirmed, your order is being processed"
```

---

## Scalability Notes

| Service | Scaling Strategy |
|---|---|
| Storefront | Horizontal — stateless, add instances freely |
| Inventory | Redis cluster for horizontal scale; single shard per product is sufficient |
| Order Service | Horizontal — stateless, Postgres connection pool via PgBouncer |
| Payment Workers | Auto-scale on SQS queue depth (see SQS_JOB_DESIGN.md) |
| Cart | Redis cluster — consistent hash by user_id |

---

## What Happens If...

**Redis goes down during the sale:**  
Inventory service circuit-breaks. Orders are rejected with `503 Service Unavailable`. Storefront continues serving product pages from CDN cache. Redis failure is recoverable in < 2 minutes via replica promotion.

**PostgreSQL goes down:**  
Inventory reservations still work (Redis). New order inserts fail → 503 for new orders. Existing payment jobs continue processing from SQS (workers have the order data they need). Recovery path: Postgres replica promotion.

**Stripe has an incident:**  
Payment workers slow down, queue depth grows, auto-scaling kicks in. Storefront is unaffected (async design). Orders queue up and process when Stripe recovers. No orders are lost. No inventory released prematurely.

**Payment worker crashes mid-payment:**  
Message visibility timeout expires → message becomes visible → new worker picks it up → Stripe idempotency key prevents double charge → order status updated correctly.
