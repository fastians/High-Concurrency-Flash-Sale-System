# Flash Sale API Reference

API for the **High-Concurrency Flash Sale** backend (100k users, 1k units, same second). System design: [SYSTEM_DESIGN.md](./SYSTEM_DESIGN.md).

Base URL: `http://localhost:8000` (or your backend origin).

**Interactive docs:** When the backend is running, see **http://localhost:8000/docs** (Swagger UI) or **http://localhost:8000/redoc** (ReDoc). OpenAPI JSON: `GET /openapi.json`.

All JSON request/response bodies use `Content-Type: application/json`.

---

## Products

### List products (with real-time stock)

```http
GET /products
```

**Response:** `200 OK`

```json
[
  {
    "id": 1,
    "name": "Limited Edition Sneaker",
    "description": "Only 1,000 units. Flash sale price.",
    "price": 100.0,
    "stock": 847
  }
]
```

- `stock` is the current available quantity from the inventory gate (real-time).

---

### Get product by ID

```http
GET /products/{product_id}
```

**Response:** `200 OK`

```json
{
  "id": 1,
  "name": "Limited Edition Sneaker",
  "description": "Only 1,000 units. Flash sale price.",
  "price": 100.0,
  "stock": 847
}
```

**Errors:** `404` — product not found (`{"error": "not_found"}`).

---

## Cart

### Add to cart

```http
POST /cart
Content-Type: application/json

{
  "user_id": "string",
  "product_id": 1,
  "quantity": 1
}
```

**Response:** `200 OK`

```json
{
  "cart": [
    {
      "product_id": 1,
      "quantity": 1,
      "name": "Limited Edition Sneaker",
      "price": 100.0
    }
  ]
}
```

Cart is transient (cache/session); no inventory is reserved.

---

### Get cart

```http
GET /cart/{user_id}
```

**Response:** `200 OK`

```json
{
  "cart": [
    {
      "product_id": 1,
      "quantity": 1,
      "name": "Limited Edition Sneaker",
      "price": 100.0
    }
  ]
}
```

---

## Orders (checkout)

### Create order (checkout)

This is the critical path: idempotency first, then inventory gate, then order created and queued.

```http
POST /orders
Content-Type: application/json

{
  "user_id": "string",
  "product_id": 1,
  "quantity": 1,
  "idempotency_key": "string"
}
```

**Idempotency:** If the same `idempotency_key` was already used, the server returns the stored response (same status and body). No second charge.

**Success:** `202 Accepted`

```json
{
  "order_id": 42,
  "status": "queued",
  "message": "Order is being processed"
}
```

Order is queued for async payment. The storefront does not wait for payment.

**Errors:**

- `409 Conflict` — sold out (inventory gate rejected). Body includes `"error": "sold_out"` so clients can show “Sold out” instead of a generic message.

```json
{
  "error": "sold_out",
  "message": "Sorry, sold out!"
}
```

---

### Get order status

```http
GET /orders/{order_id}
```

**Response:** `200 OK`

```json
{
  "id": 42,
  "user_id": "user_123",
  "product_id": 1,
  "quantity": 1,
  "amount": 100.0,
  "status": "confirmed",
  "created_at": "2025-03-05T12:00:00"
}
```

`status` is one of: `queued`, `processing`, `confirmed`, `failed`.

**Errors:** `404` — order not found (`{"error": "not_found"}`).

---

## Dashboard / ops

### Stats (for UI polling)

```http
GET /stats
```

**Response:** `200 OK`

```json
{
  "redis_stock": 847,
  "db_stock": 831,
  "queue_length": 16,
  "total_orders": 1000,
  "confirmed_orders": 831,
  "failed_orders": 12,
  "queued_orders": 157,
  "total_requests": 100000,
  "rejected_requests": 99000,
  "revenue": 83100.0,
  "sale_active": true
}
```

- `redis_stock`: current inventory at the gate.
- `db_stock`: inventory in DB (source of truth after workers run).
- `total_requests` / `rejected_requests`: in-memory counters (reset on simulate/reset).
- `sale_active`: `true` when `queue_length > 0` (sale in progress; Run simulation button is disabled until queue drains).

---

### Live events (last 20)

```http
GET /events
```

**Response:** `200 OK`

```json
{
  "events": [
    { "type": "accepted", "user_id": "user_4521" },
    { "type": "rejected", "user_id": "user_2211" }
  ]
}
```

---

### Start simulation

Resets inventory and queue, then fires many concurrent `POST /orders` requests (e.g. 100k).

```http
POST /simulate
Content-Type: application/json

{
  "total_users": 100000
}
```

**Response:** `200 OK`

```json
{
  "message": "Simulation started",
  "total_users": 100000
}
```

Simulation runs in the background. Counters and events are updated as requests complete.

---

### Reset

Resets inventory, orders, idempotency store, queue, and in-memory counters/events.

```http
POST /reset
```

**Response:** `200 OK`

```json
{
  "message": "Reset complete"
}
```

---

## Demo (run test scenarios from UI)

The dashboard at `GET /` calls these to run the same scenarios as `./scripts/test.sh`.

### List scenarios

```http
GET /demo/scenarios
```

**Response:** `200 OK`

```json
{
  "scenarios": [
    {
      "id": "consistency",
      "name": "Strict consistency (no oversell)",
      "description": "Fire 5,000 concurrent requests. Asserts confirmed ≤ 1,000 and stock ≥ 0."
    },
    { "id": "idempotency", "name": "Idempotency (no double charge)", "description": "..." },
    { "id": "availability", "name": "High availability", "description": "..." },
    { "id": "queue-resilience", "name": "Queue resilience", "description": "..." }
  ]
}
```

---

### Run one scenario

```http
POST /demo/run/{scenario_id}
```

`scenario_id` is one of: `consistency`, `idempotency`, `availability`, `queue-resilience`.

**Response:** `200 OK` (always JSON, even on server error)

```json
{
  "passed": true,
  "message": "Confirmed ≤ 1,000 (1000) and stock ≥ 0 (0). No oversell.",
  "details": { "confirmed_orders": 1000, "db_stock": 0 }
}
```

- `passed`: whether the test assertions succeeded.
- `message`: human-readable result or error.
- `details`: scenario-specific metrics (e.g. `confirmed_orders`, `failed_orders`, `queue_length`).

---

## Health / verification

### Verify payment (smoke test)

Resets state, creates one order, and waits until it is confirmed (or timeout). Used to check that the full path (checkout → queue → worker → payment) works.

```http
POST /verify-payment
```

**Response:** `200 OK` — at least one order confirmed.

```json
{ "ok": true, "message": "Payment verified" }
```

**Errors:** `500` or timeout if no order confirms in time.

---

## Admin (inventory)

### Refill inventory

Refills inventory to initial levels (from `TOTAL_STOCK` and per-product defaults). Does **not** clear orders, queue, or idempotency. Use when sold out to add stock again.

```http
POST /admin/restock
```

**Response:** `200 OK`

```json
{
  "message": "Inventory refilled",
  "products_updated": 4
}
```

---

## Admin (workers)

### Pause workers

```http
POST /admin/pause-worker
```

Stops all order-processing workers (for availability testing). Orders remain queued until workers are resumed.

**Response:** `200 OK`

```json
{ "message": "Workers paused" }
```

---

### Resume workers

```http
POST /admin/resume-worker
```

Starts 4 worker tasks again after a pause.

**Response:** `200 OK`

```json
{ "message": "Workers resumed" }
```

---

## Test (non-functional proofs)

These endpoints drive the automated tests (availability, queue resilience). Use with the demo scenarios or `./scripts/test.sh`.

| Method | Path | Purpose |
|--------|------|---------|
| POST | `/test/set-payment-timeout` | Enable/disable payment hold (query `?enable=true` or `false`). Availability test. |
| POST | `/test/release-payment-hold` | Release payment hold so workers can proceed. |
| POST | `/test/stop-workers` | Stop all worker tasks. Queue resilience test. |
| POST | `/test/start-workers` | Start 4 workers again. |

**Example**

```http
POST /test/set-payment-timeout?enable=true
POST /test/release-payment-hold
```

---

## Summary

| Method | Path | Purpose |
|--------|------|---------|
| GET | `/` | Dashboard (HTML): challenge, Run simulation, Reset, Test cases (Run test buttons), live metrics |
| GET | `/products` | List products with real-time stock |
| GET | `/products/{id}` | Get one product with stock |
| POST | `/cart` | Add to cart |
| GET | `/cart/{user_id}` | Get cart |
| POST | `/orders` | Checkout (idempotent; returns 202 when queued) |
| GET | `/orders/{id}` | Order status |
| GET | `/stats` | Dashboard stats |
| GET | `/events` | Last 20 order events |
| POST | `/simulate` | Start load simulation |
| POST | `/reset` | Reset all state |
| POST | `/verify-payment` | Smoke test: one order created and confirmed |
| GET | `/demo/scenarios` | List demo test scenarios |
| POST | `/demo/run/{scenario_id}` | Run one test scenario (consistency, idempotency, availability, queue-resilience) |
| POST | `/admin/restock` | Refill inventory (sold out → add stock again; keeps orders) |
| POST | `/admin/pause-worker` | Pause order-processing workers |
| POST | `/admin/resume-worker` | Resume workers |
| POST | `/test/set-payment-timeout` | Enable/disable payment hold (availability test) |
| POST | `/test/release-payment-hold` | Release payment hold |
| POST | `/test/stop-workers` | Stop workers (queue resilience test) |
| POST | `/test/start-workers` | Start workers again |
