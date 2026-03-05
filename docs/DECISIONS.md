# Architecture Decision Records (ADR)

> Every significant decision in this system is documented here with context, options considered, and the reasoning behind the choice made.
> 
> This document exists because **undocumented decisions become mystery bugs 6 months later.**

**Context:** These decisions support the **High-Concurrency Flash Sale** challenge — 100,000 users, 1,000 units, same second. See [dev_docs/objective.txt](dev_docs/objective.txt) for the full challenge and [ARCHITECTURE.md](ARCHITECTURE.md) for how they fit into the system.

---

## ADR-001: Redis for Inventory Counter, Not MongoDB

**Status:** Decided  
**Date:** 2026-03

### Context

The current system uses MongoDB for inventory. Under flash sale conditions (100K concurrent requests), the inventory counter must be decremented atomically with no possibility of overselling.

### Problem With MongoDB Here

MongoDB's `findOneAndUpdate` with `$inc` does provide document-level atomicity — but it has two issues at this scale:

1. **Throughput ceiling:** MongoDB's document locking model means concurrent writes to the same document serialize. At 100K RPS all hitting the same product document, this creates a queue of waiting writes that grows faster than it drains.
2. **No native compare-and-swap on counters:** We need "decrement only if result >= 0" as a single atomic operation. In MongoDB this requires a transaction, which adds round-trip overhead and further reduces throughput.

### Decision

Use **Redis `DECR`** for the live inventory counter.

Redis is single-threaded. `DECR` is atomic by design — not because of locking, but because only one operation runs at a time. This gives us:

- Sub-millisecond response time under any load
- Zero possibility of race conditions on the counter
- ~100K DECR operations per second on a single Redis instance (well within our needs)

**The pattern:**

```python
result = redis.decr(f"inventory:{product_id}")
if result < 0:
    redis.incr(f"inventory:{product_id}")  # roll back
    raise SoldOutError()
# reservation granted — write audit record to Postgres async
```

MongoDB remains appropriate for the **product catalog** (flexible schema, rich queries, read-heavy). This decision only affects the inventory counter.

### Trade-offs Accepted

- Redis is in-memory → we must persist inventory to Postgres as the source of truth and reload Redis on startup
- Redis failure means inventory check fails → we treat this as a circuit breaker, not a fallback to Mongo

---

## ADR-002: Separate SQS Queues by Job Type

**Status:** Decided  
**Date:** 2026-03

### Context

The existing system uses a single SQS queue for all async jobs (payments, fulfillment, notifications, reporting). This was causing:

- Payment jobs blocked behind bulk fulfillment export jobs
- A single slow consumer type affecting all job types
- Retry storms on one job type consuming the queue for all others
- No visibility into which job type was the bottleneck

### Decision

Split into **dedicated queues per job type**, each independently scaled:

```
payment_jobs.fifo          → payment workers (high priority, small batch)
fulfillment_jobs.fifo      → fulfillment workers (medium priority)
notification_jobs          → notification workers (standard queue, loss-tolerant)
reporting_jobs             → reporting workers (low priority, large batch)
```

Each queue has its own:
- Visibility timeout (tuned to that job's p99 latency)
- Dead letter queue with a 3-retry threshold
- Consumer auto-scaling policy

### Why FIFO for Payments and Fulfillment

SQS FIFO queues provide:
- **MessageDeduplicationId** — we use the order ID here, preventing duplicate payment processing from at-least-once delivery
- **MessageGroupId** — we use the customer ID, ensuring one customer's orders are processed in sequence

### Trade-offs Accepted

- More queues to monitor and manage (mitigated by standardized naming + shared alerting)
- FIFO queues have lower throughput ceiling (3K msg/s vs standard's near-unlimited) — acceptable for our order volume

---

## ADR-003: Idempotency Keys for Payment Operations

**Status:** Decided  
**Date:** 2026-03

### Context

The payment flow involves a network call to a third-party gateway (Stripe). Networks are unreliable. When a timeout occurs:
- The client doesn't know if the charge succeeded
- The client retries
- Without idempotency, this results in a double charge

This is not a theoretical concern — it is the default behavior of any payment integration without explicit idempotency design.

### Decision

Enforce idempotency at three layers:

**Layer 1 — Client generates a key before calling the API**
```python
idempotency_key = str(uuid.uuid4())  # generated client-side, before first attempt
```

**Layer 2 — Postgres unique constraint on the order**
```sql
ALTER TABLE orders ADD CONSTRAINT uq_idempotency_key UNIQUE (idempotency_key);
```
Any duplicate order insertion is rejected at the database level before it reaches the payment worker.

**Layer 3 — Stripe idempotency header**
```python
stripe.PaymentIntent.create(
    amount=amount,
    currency="usd",
    idempotency_key=order.idempotency_key  # Stripe caches this for 24h
)
```
Stripe returns the cached result on any retry with the same key — no double charge possible.

### What This Solves

| Failure Scenario | Without Idempotency | With Idempotency |
|---|---|---|
| Network timeout on payment call | Double charge on retry | Stripe returns cached result |
| SQS delivers message twice | Two payment attempts | Postgres constraint rejects duplicate |
| Worker crashes mid-processing | Potential double charge on restart | Stripe deduplication key prevents it |

---

## ADR-004: Async Order Acceptance (Decoupling Storefront from Payment)

**Status:** Decided  
**Date:** 2026-03

### Context

If order confirmation waits for payment to complete synchronously:
- Payment gateway p99 latency = 800ms to 2s under load
- Under 100K concurrent orders, API workers are blocked waiting on Stripe
- If Stripe has an incident, the entire storefront goes down

### Decision

Decouple acceptance from payment:

1. User hits "Buy"
2. API: validates cart, checks inventory (Redis, fast), creates order record in Postgres with status `PENDING_PAYMENT`, returns `202 Accepted` with order ID
3. API: enqueues `payment_job` to SQS
4. User sees "Order confirmed, processing payment"
5. Payment worker picks up job, calls Stripe, updates order status
6. User notified via webhook/email on success or failure

**Availability outcome:** If Stripe is down, orders queue up in SQS. The storefront continues accepting orders. Storefront availability is now independent of payment gateway availability.

### Trade-offs Accepted

- User doesn't know immediately if payment will succeed (acceptable — industry standard behavior)
- We must handle the case where payment ultimately fails and inventory must be released back → compensating transaction: `INCR` the Redis counter, update order to `PAYMENT_FAILED`

---

## ADR-005: Rate Limiting at the Edge, Not the Service

**Status:** Decided  
**Date:** 2026-03

### Context

During a flash sale, a significant portion of the 100K requests are from bots or aggressive retry loops. Letting these reach the application layer wastes compute and inflates queue depth.

### Decision

Enforce a **token bucket rate limiter at the CDN/API Gateway layer** before requests reach any application service:

- Limit: 5 requests per second per authenticated user
- Limit: 10 requests per second per IP for unauthenticated browsing
- Burst allowance: 2× for 3 seconds (handles legitimate page load bursts)
- Implementation: Redis token bucket shared across all edge nodes

Requests rejected at this layer return `429 Too Many Requests` with `Retry-After` header — they never hit the application servers or inventory service.

### Result

Under a 100K flash sale, if 40% of requests are bot/retry traffic, edge rate limiting reduces application load to ~60K RPS — a meaningful reduction that keeps the application healthy.
