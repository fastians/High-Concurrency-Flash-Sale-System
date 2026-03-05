# Requirements: Do We Solve Them? How to Test

**Purpose:** This document is the **proof** that our system solves the challenge. It maps each requirement (functional and non-functional) to (1) how we implement it and (2) how we verify it (automated tests + manual steps). For **why** we chose this architecture, see [SYSTEM_DESIGN.md](./SYSTEM_DESIGN.md) §4 Design decisions.

**Objective (design scope):** Backend for a platform where **100,000 users try to buy 1,000 units** of a high-demand item **at the same second**, with:
- **Strict consistency:** Cannot sell 101 when we have 100.
- **High availability:** Storefront stays up when payment gateway is lagging.
- **Idempotency:** Retrying a payment must not charge the user twice.

**Automated proof:** With the backend running, run `./scripts/test.sh` to execute non-functional tests (consistency, idempotency, availability, queue resilience). The same four scenarios can be run from the dashboard at http://localhost:8000 via the **Test cases** section (green **Run test** buttons); each calls `POST /demo/run/{scenario_id}` and displays ✓ Pass or ✗ Fail.

---

## Where we answer these in the application

| Requirement | Where we answer it in the application |
|-------------|--------------------------------------|
| **The challenge** (100k users, 1k units, same second) | `simulator.py`: `run_simulation()` fires 100k concurrent `POST /orders`. Gate limits success to 1k: `redis_client.decrement_inventory()` in `main.create_order()`; worker processes queue: `queue_worker.process_order()`, `start_workers()`. |
| **FR1** Product catalog + real-time availability | `app/main.py`: `GET /products` → `list_products()`, `GET /products/{id}` → `get_product()`. Stock from same gate as checkout: `redis_client.get_inventory_redis(product_id)` (and DB fallback in `database.get_product()`, `get_inventory()`). |
| **FR2** Shopping cart (transient state) | `app/main.py`: `POST /cart` → `add_to_cart()`, `GET /cart/{user_id}` → `get_cart()`. `redis_client.set_cart()`, `get_cart_redis()`; optional DB in `database.add_to_cart()`, `get_cart()`. |
| **FR3** Inventory: exactly-once, no overselling | **Gate:** `app/redis_client.py`: `decrement_inventory()` (atomic DECR; if &lt; 0, INCR back, return -1). **Source of truth:** `app/database.py`: `deduct_inventory_db()` with `WHERE product_id = $1 AND stock > 0`. **Checkout:** `app/main.py`: `create_order()` calls decrement then `create_order()` in DB; **worker:** `app/queue_worker.py`: `process_order()` deducts in DB in a transaction, compensates on payment failure. |
| **FR4** Order processing (payments → fulfillment) | `app/main.py`: `POST /orders` → `create_order()` (reserve, insert order, push queue, 202). `app/queue_worker.py`: `process_order()` pops queue, deducts in DB, simulates payment, `update_order_status("confirmed")` or `"failed")`; on failure, inventory restored in DB + Redis. |
| **NFR1** Strict consistency (no sell 101 when 100) | Same as FR3: single inventory authority (Redis gate + DB row); atomic decrement and conditional DB update. No eventual consistency: `redis_client.decrement_inventory()` + `database.deduct_inventory_db(..., conn)` in one worker transaction. |
| **NFR2** High availability (storefront up when payment lags) | Checkout **never** calls payment: `app/main.py` `create_order()` returns **202** after reserve + enqueue only; no payment call in request path. Payment runs in `app/queue_worker.py` `process_order()` (async). |
| **NFR3** Idempotency (no double charge on retry) | `app/idempotency.py`: `check_idempotency()`, `store_idempotency()` (Redis + DB). `app/main.py`: first step in `create_order()` is `check_idempotency(key)` → return stored response if present. Worker stores result by key so same key always returns same outcome. |

---

## 1. Functional Requirements

### Product catalog: browse items and check real-time availability

| Requirement | How we solve it | Where in code |
|-------------|-----------------|---------------|
| Browse items | `GET /products` and `GET /products/{id}` return product list/detail from DB. | `main.py`: `list_products()`, `get_product()` |
| Real-time availability | Stock comes from the **same** inventory gate (Redis/memory) used at checkout — no eventual consistency. | `get_inventory_redis(product_id)` in both catalog and checkout path |

**How to test**

1. Start app: `./run.sh`
2. **Browse:** `curl http://localhost:8000/products` → JSON with `id`, `name`, `price`, `stock`
3. **Real-time:** Add to cart and checkout once; call `GET /products/1` again — `stock` should be 999 (or 998, etc.). No separate stale cache.

---

### Shopping cart: manage transient state for users

| Requirement | How we solve it | Where in code |
|-------------|-----------------|---------------|
| Transient state | Cart stored in Redis (or in-memory) with TTL; optionally in DB. No inventory reserved. | `redis_client.set_cart()` / `get_cart_redis()`; `main.py`: `add_to_cart()`, `get_cart()` |

**How to test**

1. `POST /cart` with `{"user_id": "alice", "product_id": 1, "quantity": 2}` → 200, returns cart
2. `GET /cart/alice` → same items. No order created; stock unchanged until checkout.

---

### Inventory management: ensure exactly-once deduction (no overselling)

| Requirement | How we solve it | Where in code |
|-------------|-----------------|---------------|
| Exactly-once, no oversell | (1) **Gate:** Redis/memory atomic decrement; if result &lt; 0, we INCR back and return sold out. (2) **Source of truth:** Worker does conditional DB update `WHERE stock > 0`; only 1k orders can succeed. | `redis_client.decrement_inventory()` (compensate if &lt; 0); `database.deduct_inventory_db()` with `WHERE product_id = $1 AND stock > 0` |

**How to test (critical)**

1. **Simulation (recommended):** Start backend + frontend. Click **RESET**, then **START SALE**. Wait for simulation to finish.
2. **Assert:** In DB, final inventory must never go below 0 and total **confirmed** orders must be ≤ 1000.
   - `GET /stats` → `db_stock` ≥ 0, `confirmed_orders` ≤ 1000
   - Or query DB: `SELECT stock FROM inventory WHERE product_id = 1` → ≥ 0; `SELECT COUNT(*) FROM orders WHERE status = 'confirmed'` → ≤ 1000
3. **Manual:** Set `TOTAL_STOCK=2` in `.env`, reset, then send 5× `POST /orders` with different `user_id` and unique `idempotency_key`. Only 2 should get 202; 3 should get 409 (sold out). Then check DB: `stock` = 0, 2 orders in DB.

---

### Order processing: handle payments and transition to fulfillment

| Requirement | How we solve it | Where in code |
|-------------|-----------------|---------------|
| Handle payments | Worker pops order from queue, simulates payment (e.g. 95% success), updates order status. | `queue_worker.py`: `process_order()` → `payment_ok = random.random() > 0.05` then `update_order_status("confirmed")` or `"failed")` |
| Transition to fulfillment | On payment success, order is marked `confirmed`; fulfillment is the logical next step (we mark confirmed; real fulfillment would be a separate call/hook). | Same flow; `status = 'confirmed'`; doc/design says “trigger fulfillment” as post-payment step |

**How to test**

1. Create an order (e.g. one `POST /orders` with unique idempotency key, 202).
2. Poll `GET /orders/{order_id}` until status is `confirmed` or `failed`.
3. Check `GET /stats`: `confirmed_orders` and `failed_orders` increase; revenue increases for confirmed.

---

## 2. Non-Functional Requirements

### Strict consistency: you cannot sell 101 if you only have 100

| Requirement | How we solve it | Where in code |
|-------------|-----------------|---------------|
| No eventual consistency for inventory | Single gate (Redis/memory) + single DB row; atomic decrement and conditional DB update. No separate eventually-consistent cache for stock. | Same as “Inventory management” above; all stock changes go through one path |

**How to test**

- Same as **Inventory management** test: run 100k simulation; assert `db_stock` ≥ 0 and `confirmed_orders` ≤ 1000. If the system were eventually consistent, you could see 1001+ confirmed or negative stock; we do not.

---

### High availability: storefront stays up even if payment gateway is lagging

| Requirement | How we solve it | Where in code |
|-------------|-----------------|---------------|
| Storefront not blocked by payment | Checkout **never** calls the payment gateway. It reserves inventory, creates order, pushes to queue, returns **202 Accepted**. Payment runs in background workers. | `main.py`: `create_order()` returns 202 after `push_order_queue()`; no `await payment_gateway.charge()` in request path |

**How to test**

1. **Simulate slow “payment”:** In `app/queue_worker.py` temporarily change `await asyncio.sleep(0.3)` to `await asyncio.sleep(10)`. Restart app.
2. Click **START SALE**. Storefront (and all 100k HTTP requests) should complete quickly; many get 202, many 409 (sold out). No request should hang waiting for payment.
3. Revert the sleep and restart.

---

### Idempotency: re-trying a payment must not charge the user twice

| Requirement | How we solve it | Where in code |
|-------------|-----------------|---------------|
| Same idempotency key → same result, no double charge | (1) **Checkout:** First thing in `POST /orders` is idempotency lookup; if key exists, return stored response. (2) **Worker:** Stores outcome by idempotency key; payment is simulated once per key. | `main.py`: `check_idempotency()` before Redis DECR; `idempotency.store_idempotency()` after 202; `queue_worker.py` uses same key and stores result |

**How to test**

1. Pick one `idempotency_key`, e.g. `test-key-123`.
2. Send **two** identical requests:  
   `POST /orders` with same `user_id`, `product_id`, `quantity`, `idempotency_key: "test-key-123"`.
3. **Assert:** First request → 202 and creates one order. Second request → **200** (or 202) with **same** `order_id` and body (stored response); no second order created, no second charge. Check DB: only one order with that idempotency key.

```bash
# First request
curl -s -X POST http://localhost:8000/orders \
  -H "Content-Type: application/json" \
  -d '{"user_id":"u1","product_id":1,"quantity":1,"idempotency_key":"test-key-123"}'

# Second request (retry) — must return same order_id, no new order
curl -s -X POST http://localhost:8000/orders \
  -H "Content-Type: application/json" \
  -d '{"user_id":"u1","product_id":1,"quantity":1,"idempotency_key":"test-key-123"}'
```

---

## 3. Scale: 100,000 users, 1,000 units, same second

| Requirement | How we solve it | How to test |
|-------------|-----------------|-------------|
| 100k users try to buy 1k units “at the same second” | Simulator fires 100k concurrent `POST /orders` (semaphore 500). Redis/memory DECR gate allows exactly 1k to get 202; rest get 409 (sold out). Workers drain queue. | Click **START SALE** in the React dashboard (or `POST /simulate` with `total_users: 100000`). Verify: ~1k accepted (202), ~99k rejected (409); `db_stock` ≥ 0; `confirmed_orders` ≤ 1000. |

**Full regression test (manual)**

1. App: `./run.sh`
2. Frontend: `cd frontend && npm run dev` → open http://localhost:5173
3. **RESET** → then **START SALE**
4. Wait until stock and queue drain. Then check:
   - Dashboard: Stock 0; Orders ≤ 1000; Rejected ~99k; Revenue = confirmed × price
   - `GET /stats`: `redis_stock` 0, `db_stock` ≥ 0, `confirmed_orders` + `failed_orders` + `queued_orders` = total orders, `confirmed_orders` ≤ 1000
   - DB: `SELECT stock FROM inventory WHERE product_id = 1` → ≥ 0; `SELECT COUNT(*) FROM orders` = 1000 (only 1k got 202 and created orders)

---

## 4. Quick checklist

| # | Requirement | Solved? | Test |
|---|-------------|--------|------|
| 1 | Product catalog + real-time availability | Yes | `GET /products`, `GET /products/1`; stock matches after checkout |
| 2 | Cart transient state | Yes | `POST /cart`, `GET /cart/{user_id}`; no inventory change |
| 3 | Inventory exactly-once, no oversell | Yes | Run simulation; `db_stock` ≥ 0, `confirmed_orders` ≤ 1000 |
| 4 | Order processing (payments + fulfillment) | Yes | Orders move to `confirmed`/`failed`; revenue in stats |
| 5 | Strict consistency (no sell 101 when 100) | Yes | Same as #3 |
| 6 | High availability (storefront up when payment lags) | Yes | Slow down worker payment; 100k requests still return fast |
| 7 | Idempotency (no double charge) | Yes | Same idempotency key twice → same response, one order |
| 8 | 100k users, 1k units, same second | Yes | **START SALE**; ~1k 202, ~99k 409; stock and DB consistent |

---

## 5. Optional: automated test script

You can add a small script (e.g. `scripts/smoke_test.sh` or a pytest) that:

1. Starts with a clean state (e.g. `POST /reset`).
2. Calls `POST /simulate` with e.g. 1000 users (faster than 100k).
3. Waits for queue to drain (poll `GET /stats` until `queue_length` = 0 and `sale_active` = false).
4. Asserts: `db_stock` ≥ 0, `confirmed_orders` + `failed_orders` ≤ 1000 (or total orders ≤ 1000).
5. Calls `POST /orders` twice with the same idempotency key; asserts second response equals first and no duplicate order in DB.

That would give a repeatable “we solve the requirements” check.
