# System Design: High-Concurrency Flash Sale

**Purpose:** Backend system design for a **High-Concurrency Flash Sale** (e.g. Black Friday): one item, 100k users, 1k units, same second. The design is driven by the objective below; every section traces to a functional or non-functional requirement.

**For tester:**
- **Proof the system solves the problem:** see [REQUIREMENTS_AND_TESTING.md](./REQUIREMENTS_AND_TESTING.md) (requirement → implementation → how we verify). Automated tests: `./scripts/test.sh` (consistency, idempotency, availability, queue resilience).
- **How we made architecture decisions:** see **§4 Design decisions** below (rationale and alternatives considered).

---

## 1. Objective (design scope)

**The challenge:** Design the backend for a platform capable of handling a flash sale where **100,000 users try to buy 1,000 units** of a high-demand item **at the same second**.

**Functional requirements**

| # | Requirement | Description |
|---|-------------|-------------|
| FR1 | **Product catalog** | Browse items and check **real-time** availability. |
| FR2 | **Shopping cart** | Manage **transient** state for users. |
| FR3 | **Inventory management** | Ensure **exactly-once** deduction (no overselling). |
| FR4 | **Order processing** | Handle payments and transition to fulfillment. |

**Non-functional requirements (senior focus)**

| # | Requirement | Description |
|---|-------------|-------------|
| NFR1 | **Strict consistency** | Unlike ad-bidding, inventory **cannot** use eventual consistency. You cannot sell 101 items if you only have 100. |
| NFR2 | **High availability** | The **storefront must stay up** even if the payment gateway is lagging. |
| NFR3 | **Idempotency** | Re-trying a payment must **not** charge the user twice. |

**Scale:** 100,000 concurrent (or near-concurrent) users; 1,000 units; demand in the same second.

---

## 2. Architecture

### 2.1 Diagram

```mermaid
flowchart TB
    subgraph clients [Clients]
        Users[100k users]
    end

    subgraph storefront [Storefront - must stay up]
        API[API Gateway]
        Catalog[Product Catalog]
        Cart[Cart]
        Checkout[Checkout]
    end

    subgraph inventory_domain [Strict consistency boundary]
        Inventory[Inventory Service]
        InvStore[(Inventory Store)]
    end

    subgraph payments_domain [Decoupled - payment lag must not block storefront]
        OrderQueue[Order Queue]
        OrderProcessor[Order Processor]
        PaymentGateway[Payment Gateway]
        Fulfillment[Fulfillment]
    end

    Users --> API
    API --> Catalog
    API --> Cart
    API --> Checkout
    Checkout --> Inventory
    Inventory --> InvStore
    Checkout -->|"Reserve + idempotency key"| OrderQueue
    OrderQueue --> OrderProcessor
    OrderProcessor --> PaymentGateway
    OrderProcessor --> Fulfillment
    OrderProcessor -->|"Confirm or release"| Inventory
```

### 2.2 Component Responsibilities

| Component | Responsibility | Requirement(s) addressed |
|-----------|----------------|---------------------------|
| **API Gateway** | Single entry for clients; routes to catalog, cart, checkout. | — |
| **Product Catalog** | Browse products. **Real-time availability** from the same authority as inventory (no separate eventually-consistent cache for stock). | FR1 |
| **Cart** | Transient state only (e.g. cache/session, TTL). No inventory reserved; no strong consistency with inventory until checkout. | FR2 |
| **Checkout** | Validate cart → **reserve** inventory (atomic) → enqueue order with **idempotency key** → return “Order accepted”. **Does not call the payment gateway** in the request path. | FR3, FR4, NFR2, NFR3 |
| **Inventory Service** | Single authority for stock. All deductions and availability reads go through it. Exactly-once via **atomic** operations (e.g. conditional decrement). | FR3, NFR1 |
| **Order Queue** | Accepts orders from Checkout; decouples storefront from payment. | NFR2 |
| **Order Processor** | Consumes queue; calls payment gateway (with idempotency key); on success confirms reservation and triggers fulfillment; on failure releases reservation. | FR4, NFR2, NFR3 |
| **Payment Gateway** | External; called by Order Processor with idempotency key so retries do not double-charge. | NFR3 |
| **Fulfillment** | Post-payment; triggered after successful payment. | FR4 |

---

## 3. Requirement traceability

### 3.1 Product Catalog & Real-Time Availability (FR1)

- **Browse:** Catalog service returns product list and details from persistent store.
- **Real-time availability:** “In stock” is read from the **same** inventory authority used at checkout (Inventory Service or a view backed by it). No eventual consistency: the number shown is consistent with what can actually be reserved.

### 3.2 Shopping Cart – Transient State (FR2)

- Cart is a separate concern from inventory. State is **transient** (cache/session with TTL, or short-lived DB rows). No inventory is deducted at add-to-cart; consistency with inventory is only enforced at checkout.

### 3.3 Inventory – Exactly-Once, No Overselling (FR3 + NFR1)

- **Single source of truth:** One Inventory Service and one logical store (e.g. one row per product or sharded by product). All stock changes go through it.
- **Reserve at checkout:** A **conditional decrement** in a single atomic operation (e.g. “decrement by 1 if current value ≥ 1”). If it succeeds, a reservation is created (order id + quantity); if it fails, the user gets “sold out.” With 100k requests and 1k units, only 1k such operations succeed.
- **Confirm or release:** After payment, the Order Processor either **confirms** the reservation (deduction stays) or **releases** it (increment back). So we never sell more than we have.

This satisfies **strict consistency (NFR1)**: no eventual consistency for inventory; you cannot sell 101 when you have 100.

### 3.4 Order Processing – Payments & Fulfillment (FR4)

- **Checkout** only reserves inventory and enqueues the order; it does not run payment.
- **Order Processor** (async): calls Payment Gateway, then updates order status and either confirms reservation + triggers Fulfillment, or releases reservation. Fulfillment is “transition to fulfillment” after successful payment.

### 3.5 High Availability – Storefront Up When Payment Lags (NFR2)

- The storefront **never** calls the payment gateway synchronously. Checkout flow: reserve → enqueue → return **202 Accepted**.
- Payment runs in a separate **Order Processor** that consumes the queue. So payment latency or gateway outages affect the processor, not the HTTP path of the storefront. The storefront stays up.

### 3.6 Idempotency – No Double Charge (NFR3)

- Every checkout attempt is tied to an **idempotency key** (client-provided or server-generated). The order is enqueued with this key.
- **Checkout:** If the idempotency key was already seen, return the stored response (no new reserve, no new order).
- **Order Processor:** Before charging, check if this key already succeeded; if yes, skip payment. When calling the gateway, pass the same idempotency key so the gateway can deduplicate. Retrying with the same key never results in a second charge.

---

## 4. Design decisions (why this architecture)

Each decision below states what we chose, why, and what we rejected or traded off. This is where tester can see how the architecture was reasoned about.

### 4.1 Reserve-Then-Confirm for Inventory

- **Decision:** At checkout we **reserve** (atomic decrement); after payment we **confirm** (keep deduction) or **release** (increment back).
- **Why:** We need **strict consistency** (NFR1): we cannot sell 101 when we have 100. We also need **async payment** so the storefront is not blocked (NFR2). Reserve-then-confirm is the standard pattern: the inventory gate allows only 1k successful reserves; the rest get 409 (sold out). Payment runs later; only successful payments keep the deduction; failures release stock.
- **Alternatives considered:**
  - **Synchronous payment at checkout:** Would block the storefront on payment latency and violate NFR2 (high availability). Rejected.
  - **Eventual consistency for inventory:** Would allow oversell (e.g. 1001 orders for 1000 units). Rejected for this domain; NFR1 forbids it.
- **Tradeoffs:** Reservations need a TTL so abandoned checkouts do not hold stock forever. Throughput is limited by the single inventory authority; for higher scale, sharding by product can be added while keeping one strict-consistency boundary per product.

### 4.2 Asynchronous Payment (Queue + Worker)

- **Decision:** Checkout returns **202 Accepted** after reserve + enqueue; a separate **Order Processor** (worker) consumes the queue, calls the payment gateway, then confirms or releases the reservation and triggers fulfillment.
- **Why:** The requirement explicitly says “the storefront must stay up even if the payment gateway is lagging” (NFR2). The only way to achieve that is to **never call the payment gateway in the request path**. So we decouple: checkout only reserves and enqueues; payment runs in a different process/thread.
- **Alternatives considered:**
  - **Call payment gateway from checkout:** Storefront would block or time out when the gateway is slow; users would see errors or timeouts. Rejected.
  - **Fire-and-forget payment from checkout (no queue):** If the process dies after reserve but before “payment started,” we could leak reservations or lose the order. A durable queue gives at-least-once delivery and clear ownership of the order. We chose queue + worker.
- **Tradeoffs:** User sees “Order accepted” before payment is confirmed; we expose order status via polling (e.g. `GET /orders/{id}`) so the client can wait for confirmation if needed.

### 4.3 Idempotency Key End-to-End

- **Decision:** One **idempotency key** per checkout attempt (client-provided). Checkout checks it first (return stored response if seen); order and key are enqueued; Order Processor and Payment Gateway use the same key so a retry never charges twice.
- **Why:** “Re-trying a payment must not charge the user twice” (NFR3). Retries happen (network, timeouts, user double-click). The only safe approach is to treat requests with the same key as the same logical operation and return the same outcome.
- **Alternatives considered:**
  - **No idempotency:** Retries could create multiple orders and multiple charges. Rejected.
  - **Idempotency only at payment gateway:** Checkout could still create duplicate orders and reserve inventory twice for the same logical purchase. We need idempotency at checkout (one reserve, one order) and at payment (one charge). We chose end-to-end key.
- **Tradeoffs:** Client must generate and send a unique key per attempt; we store key → outcome durably (Redis + DB) so we can return the same response on retry.

---

## 5. Data flow (critical path)

1. **Browse / check availability**  
   Client → Catalog → Inventory Service (read current stock). Response is consistent with what can be reserved.

2. **Cart**  
   Client → Cart → read/write transient state. No inventory change.

3. **Checkout**  
   - Client sends cart + idempotency key.  
   - Checkout checks idempotency (if key exists, return stored response).  
   - Checkout → Inventory Service: **atomic reserve** (conditional decrement).  
   - If reserve fails → 409 Conflict (sold out).  
   - If reserve succeeds → create order record, push to Order Queue with idempotency key, store idempotency response, return **202 Accepted**.  
   - No call to Payment Gateway in this path.

4. **Order Processor (async)**  
   - Pop order from queue.  
   - If idempotency key already processed → skip payment (no double charge).  
   - Else call Payment Gateway with idempotency key.  
   - On success: confirm reservation, trigger Fulfillment.  
   - On failure/timeout: release reservation (increment inventory back).

---

## 6. Transactions, database, and replicas

### 6.1 How transactions work

- **Checkout path (storefront):** We do **not** wrap “create order + push to queue” in one DB transaction. Order of operations: (1) Idempotency check (Redis + DB read). (2) Redis atomic DECR (inventory gate). (3) Single DB **INSERT** into `orders` (one statement, auto-committed). (4) Push to Redis queue. (5) Store idempotency. If the process dies after (3) but before (4), the order exists in DB but was never enqueued; we accept this as a small risk and can repair with a periodic “orphan order” job, or we could add a two-phase flow. For the stated scale and “storefront must stay up,” we keep checkout fast and avoid a long transaction.

- **Worker path (order processing):** We **do** use a DB transaction where consistency matters:
  - **Inside one transaction:** `deduct_inventory_db(product_id)` (conditional `UPDATE inventory SET stock = stock - 1 WHERE product_id = ? AND stock > 0`) + `UPDATE orders SET status = 'processing'`. Either both commit or both roll back. So we never mark an order “processing” without deducting inventory, and we never deduct without updating the order.
  - **Outside the transaction:** Simulate payment (`await asyncio.sleep(0.3)` + random success). We intentionally do **not** hold the DB transaction open during payment so the storefront and other workers are not blocked. After payment we do a separate `UPDATE orders SET status = 'confirmed'|'failed'` and, on failure, a separate “increment inventory back” (DB + Redis). That keeps the critical “deduct + mark processing” atomic while avoiding long-held locks.

- **Why this is safe:** The inventory **gate** is Redis DECR at checkout; the DB is the **source of truth** after the worker runs. The only place we deduct in DB is inside the worker transaction; the conditional update guarantees we never go below zero. Payment failure is handled by compensating (increment back in DB and Redis).

### 6.2 How many databases we use

- **One primary database** for durable state: either **PostgreSQL** (when using Docker or a real DB) or **SQLite** (for local/dev without Docker). One connection pool, one `DATABASE_URL`. All tables (products, inventory, orders, cart, idempotency_keys) live in that single DB.
- **Redis** (or in-memory substitute) is separate: used for the **inventory gate** (atomic DECR), **order queue** (LPUSH/BRPOP), **cart cache**, and **idempotency cache**. So we use **one DB + one Redis** (or one DB + in-memory). We do **not** split orders and inventory across different databases; one DB keeps the consistency story simple (single source of truth for orders and inventory rows).

### 6.3 Replicas

- **Current implementation:** No read replicas. All reads and writes go to the **single primary** (Postgres or SQLite). For the stated scale (100k users, 1k units, one item), the primary handles load: checkout is dominated by Redis (gate + queue), and the DB does one INSERT per accepted order plus worker updates.
- **When and how to add replicas:** If we scaled to many products, high catalog read volume, or analytics, we would:
  - Add **read replicas** for **read-heavy, consistency-relaxed** paths: e.g. product catalog and “browse” queries could read from a replica with acceptable replication lag (e.g. a few hundred ms). **Inventory and order writes** would stay on the primary; **inventory availability** used at checkout must stay consistent with the gate (we already use Redis for that, not the DB). So we could route `GET /products` and `GET /products/{id}` to a replica if we had one, while all `POST /orders`, worker updates, and idempotency reads/writes hit the primary.
  - **Not** use replicas for the inventory deduction or order-creation path: those require the primary so that “deduct + update order” in one transaction stays on one node and we don’t sell 101 when we have 100.

---

## 7. Proof: how we verify the system solves the problem

We prove that each requirement is met in two ways:

1. **Automated tests** (`tests/test_nonfunctional.py`, run via `./scripts/test.sh` with backend up):
   - **Strict consistency (NFR1):** Fire 100k concurrent requests → assert `confirmed_orders` ≤ 1000 and `db_stock` ≥ 0.
   - **Idempotency (NFR3):** Same idempotency key sent 3× concurrently → assert exactly 1 order and 1 charge.
   - **High availability (NFR2):** Simulate payment gateway hold → assert `GET /products` and `POST /orders` still return 200/202; after releasing hold, queue drains.
   - **Queue resilience:** Stop workers, queue 50 orders, restart workers → assert all 50 are processed and no order is lost or duplicated.

2. **Manual verification and implementation mapping:** For each functional and non-functional requirement, [REQUIREMENTS_AND_TESTING.md](./REQUIREMENTS_AND_TESTING.md) documents **how we solve it** (where in code) and **how to test it** (curl, UI, or DB checks).

tester: run `./scripts/test.sh` (with backend running) to execute the automated proofs.

---

## 8. Requirements summary

| Requirement | Architectural response |
|-------------|------------------------|
| **FR1** Product catalog + real-time availability | Catalog reads availability from Inventory Service; no eventual consistency for “in stock”. |
| **FR2** Shopping cart transient state | Dedicated Cart; cache/session with TTL; no inventory commitment until checkout. |
| **FR3** Inventory exactly-once, no oversell | Single inventory authority; atomic reserve (conditional decrement); reserve-then-confirm with release on payment failure. |
| **FR4** Order processing (payments + fulfillment) | Checkout enqueues order; Order Processor runs payment and triggers fulfillment. |
| **NFR1** Strict consistency (no sell 101 when 100) | Same as FR3; one authority, atomic operations, no eventual consistency. |
| **NFR2** High availability (storefront up when payment lags) | Async payment via queue; storefront returns 202 after reserve + enqueue; payment in Order Processor. |
| **NFR3** Idempotency (no double charge) | Idempotency key per attempt; checked at checkout and in Order Processor; same key passed to Payment Gateway. |
| **Scale** 100k users, 1k units, same second | Inventory gate allows exactly 1k successful reserves; 99k get “sold out”; queue + workers process the 1k orders asynchronously. |

---

## 9. Out of scope

- **Technology:** No specific DB, queue, or language is mandated; the design is implementable with various stacks.
- **Auth / multi-tenancy / multiple products:** Not required for the core design; the problem focuses on one flash-sale item and the stated scale.
- **Real-time beyond availability:** “Real-time availability” means “consistent with inventory”; no assumption of WebSocket or push.
- **Fulfillment internals:** Only “transition to fulfillment” is required; internal fulfillment design is left open.

---

## 10. Document info

- **Title:** System Design – High-Concurrency Flash Sale Backend  
- **Scope:** Backend architecture and design decisions to meet the given functional and non-functional requirements at the stated scale.  
- **Related:** For API details and implementation notes, see [API_REFERENCE.md](./API_REFERENCE.md) and [REQUIREMENTS_AND_TESTING.md](./REQUIREMENTS_AND_TESTING.md).
