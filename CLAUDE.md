# Flash Sale System — AI Agent Build Instructions

## What This Repo Proves
1. **Consistency** — stock never goes negative under 100K load
2. **Idempotency** — same request fired 10x = 1 charge
3. **Availability** — payment failure doesn't kill storefront
4. **Resilience** — queue survives worker crashes

## How To Run The Proofs
- `pytest tests/test_consistency.py`  → watch it print the numbers
- `pytest tests/test_idempotency.py`  → same key, one charge
- `pytest tests/test_availability.py` → kill worker, store stays up
- `pytest tests/test_queue.py`        → crash worker, zero lost

## The Non-Negotiables (never change these)
1. Idempotency check is FIRST — before Redis DECR
2. Redis DECR must compensate on negative (INCR back)
3. DB deduction uses WHERE stock > 0
4. Worker must handle payment failure: rollback both Redis AND DB
5. POST /orders returns 202 not 200

---

## What You Are Building

A high-concurrency flash sale backend + UI demo where 100,000 simulated users
try to buy 1,000 items at the same second. This is an interview demo project.
It must be fully working, runnable with one command, and visually impressive.

---

## Tech Stack

- **Backend**: Python 3.11+ with FastAPI
- **Database**: PostgreSQL (via Docker)
- **Cache / Queue**: Redis (via Docker)
- **Worker**: Python asyncio background worker (runs inside same process)
- **Frontend**: Single file `index.html` (vanilla JS, no framework)
- **Infrastructure**: Docker Compose

Do NOT use any other frameworks or databases. Stick exactly to this stack.

---

## Project Structure

Create exactly this file structure. Do not add extra files. (Implemented repos may use `backend/app/` as the Python package with `main.py` etc. inside `app/`; run from `backend/` with `uvicorn app.main:app` or `./scripts/run.sh`.)

```
flash-sale/   (or repo root: demo/)
├── backend/
│   ├── app/                 ← or top-level in backend/
│   │   ├── main.py          ← FastAPI app + all routes
│   │   ├── database.py      ← PostgreSQL or SQLite + connection
│   │   ├── redis_client.py  ← Redis or in-memory + inventory gate
│   │   ├── queue_worker.py  ← async worker that processes orders
│   │   ├── idempotency.py   ← idempotency key check + store
│   │   └── simulator.py     ← fires 100K concurrent fake requests
│   ├── docs/                ← SYSTEM_DESIGN, API_REFERENCE, REQUIREMENTS_AND_TESTING
│   ├── scripts/             ← run.sh, run-with-docker.sh, simulate.sh, test.sh
│   ├── tests/               ← test_consistency, test_idempotency, test_availability, test_queue
│   ├── requirements.txt
│   ├── Dockerfile
│   ├── docker-compose.yml   ← postgres + redis
│   ├── .env
│   └── README.md
├── frontend/
│   └── index.html           ← single page live dashboard UI (or separate React app)
└── README.md                ← how to run in 3 commands
```

---

## Step 1 — docker-compose.yml

```yaml
version: "3.8"
services:
  postgres:
    image: postgres:15
    environment:
      POSTGRES_USER: flashsale
      POSTGRES_PASSWORD: flashsale
      POSTGRES_DB: flashsale
    ports:
      - "5432:5432"
    volumes:
      - pgdata:/var/lib/postgresql/data

  redis:
    image: redis:7
    ports:
      - "6379:6379"

volumes:
  pgdata:
```

---

## Step 2 — .env

```
DATABASE_URL=postgresql://flashsale:flashsale@localhost:5432/flashsale
REDIS_URL=redis://localhost:6379
ITEM_PRICE=100
TOTAL_STOCK=1000
```

---

## Step 3 — requirements.txt

```
fastapi==0.111.0
uvicorn==0.29.0
asyncpg==0.29.0
redis==5.0.4
python-dotenv==1.0.1
httpx==0.27.0
pydantic==2.7.1
```

---

## Step 4 — database.py

### Tables to create (run on startup):

```sql
-- Products table
CREATE TABLE IF NOT EXISTS products (
  id SERIAL PRIMARY KEY,
  name TEXT NOT NULL,
  description TEXT,
  price NUMERIC(10,2) NOT NULL,
  created_at TIMESTAMP DEFAULT NOW()
);

-- Inventory table (source of truth for stock)
CREATE TABLE IF NOT EXISTS inventory (
  id SERIAL PRIMARY KEY,
  product_id INTEGER REFERENCES products(id),
  stock INTEGER NOT NULL DEFAULT 0,
  updated_at TIMESTAMP DEFAULT NOW()
);

-- Orders table
CREATE TABLE IF NOT EXISTS orders (
  id SERIAL PRIMARY KEY,
  user_id TEXT NOT NULL,
  product_id INTEGER REFERENCES products(id),
  quantity INTEGER NOT NULL DEFAULT 1,
  amount NUMERIC(10,2) NOT NULL,
  status TEXT NOT NULL DEFAULT 'queued',
  -- status values: queued | processing | confirmed | failed
  idempotency_key TEXT UNIQUE,
  created_at TIMESTAMP DEFAULT NOW(),
  updated_at TIMESTAMP DEFAULT NOW()
);

-- Cart table (transient, stored in Redis but persisted here too)
CREATE TABLE IF NOT EXISTS cart (
  id SERIAL PRIMARY KEY,
  user_id TEXT NOT NULL,
  product_id INTEGER REFERENCES products(id),
  quantity INTEGER NOT NULL DEFAULT 1,
  created_at TIMESTAMP DEFAULT NOW(),
  UNIQUE(user_id, product_id)
);

-- Idempotency keys table
CREATE TABLE IF NOT EXISTS idempotency_keys (
  key TEXT PRIMARY KEY,
  response_status INTEGER NOT NULL,
  response_body TEXT NOT NULL,
  created_at TIMESTAMP DEFAULT NOW(),
  expires_at TIMESTAMP DEFAULT NOW() + INTERVAL '24 hours'
);
```

### Seed data (insert on startup if products table is empty):

Insert one product:
- name: "Limited Edition Sneaker"
- description: "Only 1,000 units. Flash sale price."
- price: 100.00

Insert inventory for that product with stock = 1000.

### Functions to implement in database.py:

```python
async def get_db_pool()          # creates asyncpg connection pool
async def init_db()              # creates tables + seeds data
async def get_product(id)        # returns product row
async def get_inventory(product_id)  # returns current DB stock
async def deduct_inventory_db(product_id, conn)  # deducts 1 from stock WHERE stock > 0, returns True if successful
async def create_order(user_id, product_id, amount, idempotency_key, conn)  # inserts order with status='queued'
async def update_order_status(order_id, status)  # updates order status
async def get_order(order_id)    # returns order row
async def get_stats()            # returns: total_orders, confirmed_orders, failed_orders, current_db_stock
async def add_to_cart(user_id, product_id, quantity)
async def get_cart(user_id)      # returns list of cart items with product details
```

---

## Step 5 — redis_client.py

### Functions to implement:

```python
async def get_redis()            # returns redis connection

async def init_inventory(product_id, stock)
# SET inventory:{product_id} {stock}
# Called on app startup to pre-load Redis with stock count

async def decrement_inventory(product_id) -> int
# DECR inventory:{product_id}
# Returns the new value after decrement
# If value < 0: immediately INCR back (compensate) and return -1
# This is the atomic gate — the most critical function

async def get_inventory_redis(product_id) -> int
# GET inventory:{product_id}
# Returns current Redis stock count

async def reset_inventory(product_id, stock)
# SET inventory:{product_id} {stock}
# Used to reset before each simulation run

async def push_order_queue(order_data: dict)
# LPUSH order_queue {json.dumps(order_data)}
# Pushes order job onto queue

async def pop_order_queue() -> dict | None
# BRPOP order_queue timeout=1
# Blocking pop — returns parsed dict or None

async def get_queue_length() -> int
# LLEN order_queue

async def set_cart(user_id, cart_data)
# SET cart:{user_id} {json.dumps(cart_data)} EX 3600

async def get_cart_redis(user_id)
# GET cart:{user_id} — returns parsed dict or None

async def store_idempotency(key, status, body)
# SET idempotency:{key} {json.dumps({status, body})} EX 86400

async def get_idempotency(key) -> dict | None
# GET idempotency:{key} — returns parsed dict or None
```

---

## Step 6 — idempotency.py

```python
async def check_idempotency(key: str) -> dict | None:
    # Check Redis first (fast path)
    # If not in Redis, check PostgreSQL idempotency_keys table
    # Returns {status_code, body} if found, None if not found

async def store_idempotency(key: str, status_code: int, body: dict):
    # Store in Redis (fast, with 24hr expiry)
    # Store in PostgreSQL (durable)
```

---

## Step 7 — queue_worker.py

### This runs as a background asyncio task started on app startup.

```python
async def process_order(order_data: dict):
    """
    This is the core order processing function.
    
    Steps:
    1. Get DB connection from pool
    2. BEGIN TRANSACTION
    3. Call deduct_inventory_db(product_id) 
       - If returns False: stock was 0 in DB, order fails
         UPDATE order status = 'failed'
         INCR Redis inventory back (compensate)
         COMMIT
         return
    4. UPDATE order status = 'processing'
    5. COMMIT transaction
    6. Simulate payment: await asyncio.sleep(0.3)
       - 95% success rate: random.random() > 0.05
    7. If payment success:
         UPDATE order status = 'confirmed'
         store idempotency result as confirmed
    8. If payment failed:
         UPDATE order status = 'failed'
         -- Give inventory back in DB
         UPDATE inventory SET stock = stock + 1
         -- Give inventory back in Redis
         INCR inventory:{product_id}
         store idempotency result as failed
    """

async def worker_loop():
    """
    Infinite loop:
    - Pop from Redis queue (blocking, 1s timeout)
    - If item found: asyncio.create_task(process_order(item))
    - Handle exceptions gracefully, never crash
    - Run 4 concurrent workers using asyncio.gather
    """

async def start_workers():
    # Start 4 concurrent worker_loop() coroutines
```

---

## Step 8 — main.py

### App setup:
- FastAPI app with CORS enabled for all origins
- On startup: init_db(), init_inventory(), start_workers()
- Serve frontend/index.html at GET /

### Endpoints:

#### GET /products
Returns list of all products with current Redis inventory.
```json
[{"id": 1, "name": "...", "price": 100.0, "stock": 847}]
```

#### GET /products/{product_id}
Returns single product with live Redis stock.

#### POST /cart
Body: `{"user_id": "string", "product_id": int, "quantity": int}`
Store in Redis (fast) + PostgreSQL (durable).
Returns updated cart.

#### GET /cart/{user_id}
Check Redis first, fallback to PostgreSQL.
Returns cart items with product details.

#### POST /orders
This is the critical endpoint. Implement exactly:

```
Body: {
  "user_id": "string",
  "product_id": int,
  "quantity": int,
  "idempotency_key": "string"  ← client must provide this
}

Flow:
1. Check idempotency key → if exists, return stored result (200)
2. Redis DECR inventory
   → result < 0: return 429 {"error": "sold_out", "message": "Sorry, sold out!"}
3. Create order in DB with status='queued'
4. Push to Redis queue: {order_id, user_id, product_id, quantity, amount, idempotency_key}
5. Store idempotency key with status=202
6. Return 202 {"order_id": id, "status": "queued", "message": "Order is being processed"}
```

#### GET /orders/{order_id}
Returns order with current status.

#### GET /stats
This endpoint is polled by UI every 500ms. Return:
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

Track `total_requests` and `rejected_requests` as in-memory counters on the app state (reset on each simulation run).

#### POST /simulate
Triggers the load simulation. Body: `{"total_users": 100000}`

This endpoint:
1. Resets Redis inventory to 1000
2. Resets DB inventory to 1000
3. Resets in-memory counters
4. Clears the order queue
5. Starts simulation as background task (don't await)
6. Returns immediately: `{"message": "Simulation started", "total_users": 100000}`

#### POST /reset
Resets everything back to initial state (inventory, orders, counters).
Useful for running demo multiple times.

---

## Step 9 — simulator.py

```python
async def run_simulation(total_users: int, app_state: dict):
    """
    Fires total_users concurrent HTTP requests to POST /orders.
    
    Implementation:
    - Use httpx.AsyncClient
    - Create total_users tasks all at once using asyncio.gather
    - Each task:
        user_id = f"user_{i}"
        idempotency_key = f"{user_id}:item_1:{int(time.time())}"
        POST to http://localhost:8000/orders
        body: {user_id, product_id: 1, quantity: 1, idempotency_key}
    - Track: how many got 202 (success) vs 429 (sold out)
    - Update app_state["total_requests"] and app_state["rejected_requests"]
    - Use semaphore of 500 to avoid overwhelming local network
    - Complete all requests, log final counts
    """
```

---

## Step 10 — frontend/index.html

Single HTML file. No external frameworks except one: 
Import `Chart.js` from cdnjs for the live inventory chart.

### Layout (dark theme, professional):

```
┌─────────────────────────────────────────────────────┐
│  ⚡ Flash Sale System              [START SALE]  [RESET] │
├─────────────────────────────────────────────────────┤
│                                                     │
│  ┌──────────┐  ┌──────────┐  ┌──────────┐  ┌──────────┐ │
│  │ STOCK    │  │ ORDERS   │  │ REJECTED │  │ REVENUE  │ │
│  │ 847/1000 │  │ 1,000    │  │ 99,000   │  │ $84,700  │ │
│  └──────────┘  └──────────┘  └──────────┘  └──────────┘ │
│                                                     │
│  [Inventory Chart — live line chart dropping]       │
│                                                     │
│  ┌─────────────────────┐  ┌──────────────────────┐  │
│  │ System Health       │  │ Live Order Feed       │  │
│  │ Redis  ● online     │  │ ✅ user_4521 bought   │  │
│  │ DB     ● online     │  │ ❌ user_2211 sold out │  │
│  │ Queue  ● 16 pending │  │ ✅ user_8834 bought   │  │
│  │ Workers ● 4 active  │  │ ❌ user_5523 sold out │  │
│  └─────────────────────┘  └──────────────────────┘  │
└─────────────────────────────────────────────────────┘
```

### Behavior:
- Poll `GET /stats` every 500ms
- On each poll: update all counters with smooth number animation
- Live feed: show last 20 order events (mix confirmed + rejected)
- Inventory bar: animated progress bar showing stock draining
- Chart: line chart of stock over time (last 60 data points)
- START SALE button: calls `POST /simulate` with `{"total_users": 100000}`
- RESET button: calls `POST /reset`
- Button states: disable START during active sale, re-enable when stock = 0
- Color coding: green for success, red for rejected/sold out, yellow for processing

### Styling:
- Dark background: #0a0a0f
- Accent green: #00e5a0
- Accent red: #ff4757
- Font: JetBrains Mono from Google Fonts
- Cards with subtle borders, no heavy shadows

---

## Step 11 — README.md

Repo root README should include:

- **Run in 3 commands:** From `backend/`: `./scripts/run.sh` (or `docker compose up -d` then `uvicorn app.main:app --reload` from backend). Open http://localhost:8000 and click Run simulation / START SALE.
- **What it proves:** Consistency (no oversell), idempotency, availability, queue resilience — with pointers to dashboard Run test buttons or `pytest tests/`.
- **What it demonstrates:** Redis DECR gate, queue + 4 workers, idempotency keys, two-phase confirm.
- **Docs:** Link to `backend/README.md`, `backend/docs/` (SYSTEM_DESIGN, API_REFERENCE, REQUIREMENTS_AND_TESTING).

Optional: support **no-Docker** run with SQLite + in-memory Redis (`USE_SQLITE=1`, `REDIS_URL=memory` in `.env`).

---

## Critical Implementation Rules

These are non-negotiable. Get these right:

### 1. Redis DECR must compensate on negative
```python
result = await redis.decr(f"inventory:{product_id}")
if result < 0:
    await redis.incr(f"inventory:{product_id}")  # give it back
    return -1  # signal: sold out
```

### 2. DB deduction must use WHERE stock > 0
```sql
UPDATE inventory 
SET stock = stock - 1, updated_at = NOW()
WHERE product_id = $1 AND stock > 0
RETURNING stock
```
If no rows updated → stock was already 0 → order fails.

### 3. POST /orders must return 202 not 200
Order is queued, not confirmed. Use HTTP 202 Accepted.

### 4. Worker must handle payment failure gracefully
If payment fails: rollback inventory in both Redis AND DB.

### 5. Idempotency check is FIRST thing in POST /orders
Before Redis DECR. Before anything else.

### 6. Simulation resets state completely before running
Every demo run starts fresh: stock=1000, orders cleared, counters=0.

### 7. Stats endpoint must be fast
No heavy queries. Use in-memory counters for request counts.
Only query DB for order counts (fast indexed query).

---

## What "Done" Looks Like

When complete, this must work:

1. `docker-compose up -d` starts postgres + redis
2. `uvicorn backend.main:app --reload` starts server
3. Open `http://localhost:8000`
4. See the dashboard with stock at 1000
5. Click START SALE
6. Watch 100,000 requests fire
7. Watch inventory drain to 0 in seconds
8. See exactly 1,000 orders created — never 1,001
9. Live feed shows confirmed + rejected in real time
10. Click RESET → stock back to 1000 → run again

The most important thing: **stock must never go below 0 in the database.**
That is the entire point of the system.
