"""
FastAPI app: catalog, cart, checkout, orders, stats, simulate, reset, demo tests.
"""
import asyncio
import logging
import os
import time
from pathlib import Path

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")

try:
    from dotenv import load_dotenv
    load_dotenv()
except ModuleNotFoundError:
    pass  # .env not loaded; use shell/Docker env
import httpx
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

from app import database
from app import redis_client
from app import idempotency
from app import queue_worker
from app.simulator import run_simulation

app = FastAPI(title="Flash Sale API")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# In-memory counters and last 20 events for dashboard
app.state.counters = {"total_requests": 0, "rejected_requests": 0}
app.state.events = []  # max 20: { type: "accepted"|"rejected", user_id }


@app.on_event("startup")
async def startup():
    await database.init_db()
    # Init Redis inventory for every product (so catalog + flash sale all have a gate)
    for product_id, stock in await database.get_all_inventory():
        await redis_client.init_inventory(product_id, stock)
    queue_worker.start_workers()
    print("Flash Sale: Workers started (4). Orders will be processed from the queue and revenue will update.", flush=True)


# --- Models ---


class CartItem(BaseModel):
    user_id: str
    product_id: int
    quantity: int


class CreateOrder(BaseModel):
    user_id: str
    product_id: int
    quantity: int
    idempotency_key: str


class SimulateRequest(BaseModel):
    total_users: int = 100_000


# --- Static ---


@app.get("/")
async def root():
    """Frontend: run simulation and see how the system responds (for tester)."""
    from fastapi.responses import HTMLResponse
    return HTMLResponse("""
<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Flash Sale System — System Design Case Study</title>
  <link href="https://fonts.googleapis.com/css2?family=JetBrains+Mono:wght@400;600&display=swap" rel="stylesheet">
  <style>
    * { box-sizing: border-box; }
    body {
      font-family: 'JetBrains Mono', monospace;
      background: #0a0a0f;
      color: #e0e0e0;
      margin: 0;
      padding: 1.5rem;
      min-height: 100vh;
    }
    .wrap { max-width: 900px; margin: 0 auto; }
    h1 { font-size: 1.25rem; font-weight: 600; margin: 0 0 0.25rem 0; color: #fff; letter-spacing: 0.02em; }
    .challenge { color: #888; font-size: 0.8rem; margin-bottom: 1.25rem; }
    .challenge strong { color: #00e5a0; }
    .proof {
      background: rgba(0,229,160,0.08);
      border: 1px solid #00e5a0;
      color: #00e5a0;
      padding: 0.6rem 1rem;
      border-radius: 6px;
      font-size: 0.9rem;
      margin-bottom: 1.25rem;
    }
    .proof.fail { background: rgba(255,71,87,0.08); border-color: #ff4757; color: #ff4757; }
    .proof.pending { background: rgba(200,180,0,0.08); border-color: #c4b400; color: #e6dc6c; }
    .actions { display: flex; gap: 0.75rem; margin-bottom: 1.5rem; flex-wrap: wrap; }
    .btn {
      font-family: inherit;
      font-size: 0.85rem;
      padding: 0.6rem 1.2rem;
      border-radius: 6px;
      cursor: pointer;
      border: none;
      font-weight: 600;
    }
    .btn-run { background: #00e5a0; color: #0a0a0f; }
    .btn-run:hover:not(:disabled) { background: #00ffb3; }
    .btn-reset { background: transparent; color: #888; border: 1px solid #444; }
    .btn-reset:hover { color: #fff; border-color: #666; }
    .btn:disabled { opacity: 0.5; cursor: not-allowed; }
    .msg { font-size: 0.8rem; color: #888; margin-top: 0.5rem; }
    .grid {
      display: grid;
      grid-template-columns: repeat(auto-fill, minmax(140px, 1fr));
      gap: 0.75rem;
      margin-bottom: 1.5rem;
    }
    .card {
      background: rgba(255,255,255,0.03);
      border: 1px solid #222;
      border-radius: 8px;
      padding: 0.9rem;
    }
    .card .label { font-size: 0.7rem; color: #666; text-transform: uppercase; letter-spacing: 0.05em; margin-bottom: 0.25rem; }
    .card .value { font-size: 1.25rem; font-weight: 600; color: #fff; }
    .card .value.green { color: #00e5a0; }
    .card .value.red { color: #ff4757; }
    .card .value.yellow { color: #e6dc6c; }
    .bar-wrap { margin-bottom: 1.5rem; }
    .bar-wrap .bar-label { display: flex; justify-content: space-between; font-size: 0.75rem; color: #666; margin-bottom: 0.35rem; }
    .bar-bg { height: 12px; background: #1a1a1f; border-radius: 6px; overflow: hidden; }
    .bar-fill { height: 100%; background: linear-gradient(90deg, #00e5a0, #00c484); border-radius: 6px; transition: width 0.4s ease; }
    .bar-fill.drain { background: linear-gradient(90deg, #e6dc6c, #c4b400); }
    .bar-fill.empty { background: #333; }
    .feed-title { font-size: 0.7rem; color: #666; text-transform: uppercase; letter-spacing: 0.05em; margin-bottom: 0.5rem; }
    .feed {
      background: rgba(0,0,0,0.2);
      border: 1px solid #222;
      border-radius: 6px;
      padding: 0.6rem;
      max-height: 200px;
      overflow-y: auto;
      font-size: 0.8rem;
    }
    .feed-item { padding: 0.2rem 0; border-bottom: 1px solid #1a1a1a; }
    .feed-item:last-child { border-bottom: none; }
    .feed-item.ok { color: #00e5a0; }
    .feed-item.no { color: #ff4757; }
    .footer { margin-top: 1.5rem; font-size: 0.75rem; color: #555; }
    .footer a { color: #00e5a0; }
    .section-title { font-size: 0.85rem; font-weight: 600; color: #fff; margin: 1.5rem 0 0.75rem 0; }
    .edge-cases { display: flex; flex-direction: column; gap: 0.75rem; }
    .edge-card {
      background: rgba(255,255,255,0.03);
      border: 1px solid #222;
      border-radius: 8px;
      padding: 0.9rem;
    }
    .edge-card h3 { font-size: 0.85rem; margin: 0 0 0.35rem 0; color: #00e5a0; }
    .edge-card p { font-size: 0.75rem; color: #888; margin: 0 0 0.5rem 0; line-height: 1.4; }
    .edge-card .row { display: flex; align-items: center; gap: 0.75rem; flex-wrap: wrap; }
    .btn-demo { font-family: inherit; font-size: 0.85rem; padding: 0.5rem 1rem; border-radius: 6px; cursor: pointer; background: #00e5a0; color: #0a0a0f; border: none; font-weight: 600; }
    .btn-demo:hover:not(:disabled) { background: #00ffb3; }
    .btn-demo:disabled { opacity: 0.6; cursor: wait; }
    .demo-result { font-size: 0.8rem; margin-top: 0.5rem; padding: 0.5rem; border-radius: 4px; }
    .demo-result.pass { background: rgba(0,229,160,0.1); color: #00e5a0; border: 1px solid rgba(0,229,160,0.3); }
    .demo-result.fail { background: rgba(255,71,87,0.1); color: #ff4757; border: 1px solid rgba(255,71,87,0.3); }
    .demo-result.running { color: #e6dc6c; }
    .req-box { background: rgba(255,255,255,0.03); border: 1px solid #333; border-radius: 8px; padding: 1rem; margin-bottom: 1.25rem; }
    .req-box h2 { font-size: 0.8rem; color: #00e5a0; margin: 0 0 0.5rem 0; text-transform: uppercase; letter-spacing: 0.05em; }
    .req-box .brief { font-size: 0.8rem; color: #ccc; margin-bottom: 0.75rem; line-height: 1.5; }
    .req-box ul { margin: 0; padding-left: 1.2rem; font-size: 0.75rem; color: #888; line-height: 1.6; }
    .req-box .fr { margin-bottom: 0.35rem; }
    .req-box .nfr { margin-top: 0.5rem; }
    .sale-status { font-size: 0.8rem; color: #888; margin: -0.5rem 0 0.75rem 0; }
    .sale-status strong { color: #00e5a0; }
    .tests-section { background: rgba(0,229,160,0.06); border: 1px solid rgba(0,229,160,0.35); border-radius: 8px; padding: 1rem; margin: 1.25rem 0; }
    .tests-section .section-title { margin-top: 0; }
    .revenue-line { font-size: 1.1rem; font-weight: 600; color: #00e5a0; margin: 0.75rem 0; padding: 0.5rem 0; border-bottom: 1px solid #333; }
  </style>
</head>
<body>
  <div class="wrap">
    <h1>Flash Sale System</h1>

    <div class="req-box">
      <h2>The challenge</h2>
      <p class="brief">Design the backend for a platform capable of handling a &quot;Flash Sale&quot; (e.g. Black Friday), where <strong>100,000 users</strong> try to buy <strong>1,000 units</strong> of a high-demand item <strong>at the same second</strong>.</p>
      <ul class="fr">
        <li><strong>Product catalog:</strong> Browse items and check real-time availability.</li>
        <li><strong>Shopping cart:</strong> Manage transient state for users.</li>
        <li><strong>Inventory:</strong> Ensure exactly-once deduction (no overselling).</li>
        <li><strong>Order processing:</strong> Handle payments and transition to fulfillment.</li>
      </ul>
      <ul class="nfr">
        <li><strong>Strict consistency:</strong> You cannot sell 101 items if you only have 100.</li>
        <li><strong>High availability:</strong> The storefront must stay up even if the payment gateway is lagging.</li>
        <li><strong>Idempotency:</strong> Re-trying a payment must not charge the user twice.</li>
      </ul>
    </div>

    <p class="challenge">This UI runs the system in action: checkout returns 202 and queues the order; a <strong>worker runs payment</strong> (simulated, ~95% success) then marks the order Confirmed or Failed. Use the controls below to see proof (no oversell, availability, idempotency).</p>

    <div id="proof" class="proof pending">Loading…</div>
    <div id="saleStatus" class="sale-status"></div>

    <div class="actions">
      <button id="run" class="btn btn-run" onclick="runSimulation()">Run simulation (100k requests)</button>
      <button id="reset" class="btn btn-reset" onclick="resetSale()">Reset</button>
      <button id="restock" class="btn btn-demo" onclick="restockInventory()" title="Refill inventory when sold out (keeps orders)">Refill inventory</button>
      <button id="verifyPayment" class="btn btn-demo" onclick="verifyPayment()">Verify payment (1 order → confirmed)</button>
    </div>
    <p id="msg" class="msg"></p>
    <p id="verifyResult" class="msg" style="display:none;"></p>
    <p id="runHint" class="msg" style="color:#666;font-size:0.75rem;">Run is disabled while the sale is in progress; it re-enables when the queue is empty (or click Reset to clear and run again).</p>

    <div class="tests-section" id="test-cases">
      <p class="section-title">▶ Test cases — click green Run test on each row</p>
      <div class="edge-cases" id="edgeCases">
      <div class="edge-card" data-id="consistency">
        <h3>1. Strict consistency (no oversell)</h3>
        <p>Fire 5,000 concurrent requests. Asserts confirmed &le; 1,000 and stock &ge; 0.</p>
        <div class="row"><button type="button" class="btn-demo" onclick="runDemo('consistency')">Run test</button><span class="demo-result" id="result-consistency" style="display:none;"></span></div>
      </div>
      <div class="edge-card" data-id="idempotency">
        <h3>2. Idempotency (no double charge)</h3>
        <p>Send same idempotency key 3&times; concurrently. Asserts exactly 1 order and 1 charge.</p>
        <div class="row"><button type="button" class="btn-demo" onclick="runDemo('idempotency')">Run test</button><span class="demo-result" id="result-idempotency" style="display:none;"></span></div>
      </div>
      <div class="edge-card" data-id="availability">
        <h3>3. High availability (storefront up when payment lags)</h3>
        <p>Hold payment in worker; check storefront still responds; release hold and queue drains.</p>
        <div class="row"><button type="button" class="btn-demo" onclick="runDemo('availability')">Run test</button><span class="demo-result" id="result-availability" style="display:none;"></span></div>
      </div>
      <div class="edge-card" data-id="queue-resilience">
        <h3>4. Queue resilience (no orders lost)</h3>
        <p>Stop workers, queue 50 orders, restart workers. Asserts all 50 process, none lost.</p>
        <div class="row"><button type="button" class="btn-demo" onclick="runDemo('queue-resilience')">Run test</button><span class="demo-result" id="result-queue-resilience" style="display:none;"></span></div>
      </div>
    </div>
    </div>

    <p class="section-title">Payment &amp; revenue (updates every 0.5s as workers confirm orders)</p>
    <div id="revenueLine" class="revenue-line">Revenue: $0</div>
    <p style="font-size:0.75rem;color:#666;margin:-0.25rem 0 0.5rem 0;">Confirmed = paid; Failed = payment failed or sold out in worker. If these stay 0 after a run, check the terminal for [worker] errors.</p>
    <div class="grid" id="grid">Loading…</div>

    <div class="bar-wrap">
      <div class="bar-label"><span>Inventory at gate (Redis)</span><span id="barText">0 / 1000</span></div>
      <div class="bar-bg"><div id="barFill" class="bar-fill" style="width: 100%"></div></div>
    </div>

    <div class="feed-title">Live feed (last 20): accepted (202) vs rejected (409 sold out)</div>
    <div class="feed" id="feed">—</div>

 

    <div class="footer">
      For tester: design decisions and proof → <a href="/docs">API docs</a> · Repo: <code>docs/SYSTEM_DESIGN.md</code>, <code>docs/REQUIREMENTS_AND_TESTING.md</code> · Full test suite: <code>./scripts/test.sh</code>
    </div>
  </div>

  <script>
    const runBtn = document.getElementById('run');
    const resetBtn = document.getElementById('reset');
    const msgEl = document.getElementById('msg');
    const proofEl = document.getElementById('proof');
    const saleStatusEl = document.getElementById('saleStatus');
    const revenueLineEl = document.getElementById('revenueLine');
    const gridEl = document.getElementById('grid');
    const barFill = document.getElementById('barFill');
    const barText = document.getElementById('barText');
    const feedEl = document.getElementById('feed');

    async function runSimulation() {
      runBtn.disabled = true;
      msgEl.textContent = 'Starting simulation… 100k concurrent requests firing.';
      try {
        const r = await fetch('/simulate', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{"total_users": 100000}' });
        const j = await r.json();
        msgEl.textContent = (j.message || 'Started.') + ' Watch metrics update below.';
      } catch (e) {
        msgEl.textContent = 'Error: ' + e.message;
        runBtn.disabled = false;
      }
    }

    async function resetSale() {
      try {
        await fetch('/reset', { method: 'POST' });
        msgEl.textContent = 'Reset complete. You can run the simulation again.';
      } catch (e) {
        msgEl.textContent = 'Error: ' + e.message;
      }
    }

    async function restockInventory() {
      try {
        const r = await fetch('/admin/restock', { method: 'POST' });
        const j = await r.json();
        msgEl.textContent = j.message || 'Inventory refilled.';
      } catch (e) {
        msgEl.textContent = 'Error: ' + e.message;
      }
    }

    async function verifyPayment() {
      const verifyResultEl = document.getElementById('verifyResult');
      verifyResultEl.style.display = 'block';
      verifyResultEl.textContent = 'Verifying (reset + 1 order, waiting for confirmed)…';
      verifyResultEl.style.color = '#666';
      try {
        const r = await fetch('/verify-payment', { method: 'POST' });
        const j = await r.json();
        if (j.success) {
          verifyResultEl.textContent = '✓ ' + (j.message || '') + ' Confirmed: ' + j.confirmed_orders + ', Revenue: ' + (j.revenue != null ? '$' + j.revenue : '—');
          verifyResultEl.style.color = '#00e5a0';
        } else {
          verifyResultEl.textContent = '✗ ' + (j.message || 'No payment approved.');
          verifyResultEl.style.color = '#ff4757';
        }
      } catch (e) {
        verifyResultEl.textContent = 'Error: ' + e.message;
        verifyResultEl.style.color = '#ff4757';
      }
    }

    function fmt(n) { return Number(n ?? 0).toLocaleString(); }
    function fmtMoney(n) { return '$' + Number(n ?? 0).toLocaleString('en-US', { minimumFractionDigits: 0, maximumFractionDigits: 0 }); }

    async function refresh() {
      try {
        const [statsRes, eventsRes] = await Promise.all([fetch('/stats'), fetch('/events')]);
        const s = await statsRes.json();
        const e = await eventsRes.json();

        runBtn.disabled = !!s.sale_active;
        var paymentsProcessed = (s.confirmed_orders || 0) + (s.failed_orders || 0);
        if (s.sale_active) {
          msgEl.textContent = 'Sale in progress. Queue draining…';
          saleStatusEl.innerHTML = 'Status: <strong>In progress</strong> — Requests: ' + fmt(s.total_requests) + ' | Queue: ' + fmt(s.queue_length) + ' | <strong>Payments processed: ' + fmt(paymentsProcessed) + '</strong> (' + fmt(s.confirmed_orders) + ' confirmed, ' + fmt(s.failed_orders) + ' failed)';
        } else if (s.total_requests > 0 || paymentsProcessed > 0) {
          msgEl.textContent = 'Sale finished. All requests and payments processed.';
          saleStatusEl.innerHTML = 'Status: <strong>Sale complete</strong> — Requests: ' + fmt(s.total_requests) + ' | <strong>Payments processed: ' + fmt(paymentsProcessed) + '</strong> (' + fmt(s.confirmed_orders) + ' confirmed, ' + fmt(s.failed_orders) + ' failed)';
        } else {
          msgEl.textContent = '';
          saleStatusEl.textContent = '';
        }

        var revenue = Number(s.revenue);
        if (isNaN(revenue)) revenue = 0;
        revenueLineEl.textContent = 'Revenue: ' + fmtMoney(revenue);
        revenueLineEl.style.display = 'block';
        revenueLineEl.setAttribute('data-revenue', String(revenue));

        const ok = s.confirmed_orders <= 1000 && (s.db_stock ?? 0) >= 0;
        const done = !s.sale_active && (s.total_requests > 0 || s.confirmed_orders > 0);
        if (done && ok) {
          proofEl.className = 'proof';
          proofEl.textContent = '✓ No oversell: confirmed ≤ 1,000 and stock ≥ 0. System behaved correctly under 100k concurrent requests.';
        } else if (done && !ok) {
          proofEl.className = 'proof fail';
          proofEl.textContent = '✗ Invariant violated: confirmed > 1,000 or stock < 0. Check backend.';
        } else {
          proofEl.className = 'proof pending';
          proofEl.textContent = s.sale_active ? '⏳ Sale in progress…' : 'Run simulation to see proof (no oversell, storefront stays up).';
        }

        gridEl.innerHTML =
          '<div class="card"><div class="label">Stock (gate)</div><div class="value">' + fmt(s.redis_stock) + ' / 1,000</div></div>' +
          '<div class="card"><div class="label">Total requests</div><div class="value">' + fmt(s.total_requests) + '</div></div>' +
          '<div class="card"><div class="label">Accepted (202)</div><div class="value green">' + fmt(s.total_orders) + '</div></div>' +
          '<div class="card"><div class="label">Rejected (sold out)</div><div class="value red">' + fmt(s.rejected_requests) + '</div></div>' +
          '<div class="card"><div class="label">Payments processed</div><div class="value">' + fmt(paymentsProcessed) + '</div></div>' +
          '<div class="card"><div class="label">Confirmed (paid)</div><div class="value green">' + fmt(s.confirmed_orders) + '</div></div>' +
          '<div class="card"><div class="label">Failed (payment)</div><div class="value red">' + fmt(s.failed_orders) + '</div></div>' +
          '<div class="card"><div class="label">Queue</div><div class="value yellow">' + fmt(s.queue_length) + '</div></div>' +
          '<div class="card"><div class="label">Revenue</div><div class="value" id="revenueCard">' + fmtMoney(revenue) + '</div></div>';

        const pct = Math.max(0, Math.min(100, (s.redis_stock / 1000) * 100));
        barFill.style.width = pct + '%';
        barFill.className = 'bar-fill' + (pct <= 0 ? ' empty' : pct < 100 ? ' drain' : '');
        barText.textContent = fmt(s.redis_stock) + ' / 1,000';

        const events = (e.events || []).slice(-20).reverse();
        feedEl.innerHTML = events.length ? events.map(x =>
          '<div class="feed-item ' + (x.type === 'accepted' ? 'ok' : 'no') + '">' +
          (x.type === 'accepted' ? '✓ 202' : '✗ 409') + ' ' + (x.user_id || '') + '</div>'
        ).join('') : '—';
      } catch (_) {
        gridEl.textContent = 'Could not load. Is the backend running?';
        proofEl.className = 'proof fail';
        proofEl.textContent = 'Cannot reach backend. Start it with ./run.sh';
        saleStatusEl.textContent = '';
        revenueLineEl.textContent = '';
        feedEl.textContent = '—';
        runBtn.disabled = false;
      }
    }
    refresh();
    setInterval(refresh, 500);

    // Edge-case demos: Run test button calls POST /demo/run/{id}
    window.runDemo = async function(id) {
      const btn = document.querySelector('.edge-card[data-id="' + id + '"] .btn-demo');
      const resultEl = document.getElementById('result-' + id);
      if (!btn || !resultEl) return;
      btn.disabled = true;
      resultEl.style.display = 'block';
      resultEl.className = 'demo-result running';
      resultEl.textContent = 'Running…';
      try {
        const r = await fetch('/demo/run/' + id, { method: 'POST' });
        var j;
        try {
          j = await r.json();
        } catch (_) {
          resultEl.className = 'demo-result fail';
          resultEl.textContent = '✗ Server returned non-JSON (status ' + r.status + '). Check backend logs.';
          btn.disabled = false;
          return;
        }
        resultEl.className = 'demo-result ' + (j.passed ? 'pass' : 'fail');
        resultEl.textContent = (j.passed ? '✓ ' : '✗ ') + (j.message || '');
      } catch (e) {
        resultEl.className = 'demo-result fail';
        resultEl.textContent = '✗ Error: ' + e.message;
      }
      btn.disabled = false;
    };
  </script>
</body>
</html>
    """)


# --- Products ---


@app.get("/products")
async def list_products():
    async with (await database.get_db_pool()).acquire() as conn:
        rows = await conn.fetch("SELECT id, name, description, price FROM products")
    result = []
    for r in rows:
        stock = await redis_client.get_inventory_redis(r["id"])
        result.append({
            "id": r["id"],
            "name": r["name"],
            "description": r["description"],
            "price": float(r["price"]),
            "stock": stock,
        })
    return result


@app.get("/products/{product_id}")
async def get_product(product_id: int):
    p = await database.get_product(product_id)
    if p is None:
        return JSONResponse(content={"error": "not_found"}, status_code=404)
    stock = await redis_client.get_inventory_redis(product_id)
    return {
        "id": p["id"],
        "name": p["name"],
        "description": p["description"],
        "price": float(p["price"]),
        "stock": stock,
    }


# --- Cart ---


@app.post("/cart")
async def add_to_cart(item: CartItem):
    await database.add_to_cart(item.user_id, item.product_id, item.quantity)
    cart = await database.get_cart(item.user_id)
    # Also store in Redis for fast read
    await redis_client.set_cart(item.user_id, [{"product_id": r["product_id"], "quantity": r["quantity"], "name": r["name"], "price": float(r["price"])} for r in cart])
    return {"cart": cart}


@app.get("/cart/{user_id}")
async def get_cart(user_id: str):
    cart = await redis_client.get_cart_redis(user_id)
    if cart is not None:
        return {"cart": cart}
    cart = await database.get_cart(user_id)
    if cart:
        await redis_client.set_cart(user_id, [{"product_id": r["product_id"], "quantity": r["quantity"], "name": r["name"], "price": float(r["price"])} for r in cart])
    return {"cart": cart or []}


# --- Orders (critical path) ---


@app.post("/orders")
async def create_order(body: CreateOrder, request: Request):
    # 1. Idempotency check first
    existing = await idempotency.check_idempotency(body.idempotency_key)
    if existing is not None:
        return JSONResponse(content=existing["body"], status_code=existing["status_code"])

    # 2. Redis DECR gate
    new_stock = await redis_client.decrement_inventory(body.product_id)
    if new_stock < 0:
        evts = getattr(request.app.state, "events", [])
        evts.append({"type": "rejected", "user_id": body.user_id})
        request.app.state.events = evts[-20:]
        return JSONResponse(
            content={"error": "sold_out", "message": "Sorry, sold out!"},
            status_code=409,
        )

    price = float(os.getenv("ITEM_PRICE", "100"))
    amount = price * body.quantity

    try:
        pool = await database.get_db_pool()
        async with pool.acquire() as conn:
            order_id = await database.create_order(
                body.user_id, body.product_id, amount, body.idempotency_key, conn
            )
    except Exception as e:
        # Duplicate idempotency_key (race: another request created the order first)
        if "UniqueViolation" in type(e).__name__ or "IntegrityError" in type(e).__name__ or "UNIQUE" in str(e):
            await redis_client.incr_inventory(body.product_id)
            order_id = await database.get_order_id_by_idempotency_key(body.idempotency_key)
            if order_id is not None:
                response_body = {
                    "order_id": order_id,
                    "status": "queued",
                    "message": "Order is being processed",
                }
                await idempotency.store_idempotency(body.idempotency_key, 202, response_body)
                return JSONResponse(content=response_body, status_code=202)
        raise

    order_data = {
        "order_id": order_id,
        "user_id": body.user_id,
        "product_id": body.product_id,
        "quantity": body.quantity,
        "amount": amount,
        "idempotency_key": body.idempotency_key,
    }
    await redis_client.push_order_queue(order_data)

    response_body = {
        "order_id": order_id,
        "status": "queued",
        "message": "Order is being processed",
    }
    await idempotency.store_idempotency(body.idempotency_key, 202, response_body)

    evts = getattr(request.app.state, "events", [])
    evts.append({"type": "accepted", "user_id": body.user_id})
    request.app.state.events = evts[-20:]

    return JSONResponse(content=response_body, status_code=202)


@app.get("/orders/{order_id}")
async def get_order(order_id: int):
    order = await database.get_order(order_id)
    if order is None:
        return JSONResponse(content={"error": "not_found"}, status_code=404)
    return {
        "id": order["id"],
        "user_id": order["user_id"],
        "product_id": order["product_id"],
        "quantity": order["quantity"],
        "amount": float(order["amount"]),
        "status": order["status"],
        "created_at": str(order["created_at"]),
    }


# --- Stats ---


@app.get("/events")
async def events(request: Request):
    """Last 20 order events (accepted/rejected) for live feed."""
    evts = getattr(request.app.state, "events", [])
    return {"events": evts}


@app.get("/stats")
async def stats(request: Request):
    product_id = 1
    redis_stock = await redis_client.get_inventory_redis(product_id)
    queue_length = await redis_client.get_queue_length()
    db_stats = await database.get_stats()
    counters = getattr(request.app.state, "counters", {"total_requests": 0, "rejected_requests": 0})
    total_requests = counters.get("total_requests", 0)
    rejected_requests = counters.get("rejected_requests", 0)
    sale_active = queue_length > 0  # "Sale in progress" = queue not drained (so Run button stays disabled until done)
    revenue = db_stats.get("revenue")
    if revenue is None:
        revenue = 0.0
    else:
        try:
            revenue = float(revenue)
        except (TypeError, ValueError):
            revenue = 0.0
    payload = {
        "redis_stock": int(redis_stock) if redis_stock is not None else 0,
        "db_stock": int(db_stats.get("db_stock", 0) or 0),
        "queue_length": int(queue_length) if queue_length is not None else 0,
        "total_orders": int(db_stats.get("total_orders", 0) or 0),
        "confirmed_orders": int(db_stats.get("confirmed_orders", 0) or 0),
        "failed_orders": int(db_stats.get("failed_orders", 0) or 0),
        "queued_orders": int(db_stats.get("queued_orders", 0) or 0),
        "total_requests": int(total_requests) if total_requests is not None else 0,
        "rejected_requests": int(rejected_requests) if rejected_requests is not None else 0,
        "revenue": revenue,
        "sale_active": bool(sale_active),
    }
    return JSONResponse(content=payload, headers={"Cache-Control": "no-store, no-cache, must-revalidate"})


# --- Simulate ---


@app.post("/simulate")
async def simulate(body: SimulateRequest, request: Request):
    product_id = 1
    stock = int(os.getenv("TOTAL_STOCK", "1000"))
    await redis_client.reset_inventory(product_id, stock)
    pool = await database.get_db_pool()
    async with pool.acquire() as conn:
        await conn.execute("UPDATE inventory SET stock = $1, updated_at = NOW() WHERE product_id = $2", stock, product_id)
    request.app.state.counters["total_requests"] = 0
    request.app.state.counters["rejected_requests"] = 0
    request.app.state.events = []
    await redis_client.redis_delete_queue()
    async with pool.acquire() as conn:
        await conn.execute("DELETE FROM orders")
        await conn.execute("DELETE FROM idempotency_keys")
    # Start simulation in background
    asyncio.create_task(run_simulation(body.total_users, request.app.state.counters))
    return {"message": "Simulation started", "total_users": body.total_users}


@app.post("/reset")
async def reset(request: Request):
    product_id = 1
    stock = int(os.getenv("TOTAL_STOCK", "1000"))
    await redis_client.reset_inventory(product_id, stock)
    pool = await database.get_db_pool()
    async with pool.acquire() as conn:
        await conn.execute("UPDATE inventory SET stock = $1, updated_at = NOW() WHERE product_id = $2", stock, product_id)
        await conn.execute("DELETE FROM orders")
        await conn.execute("DELETE FROM idempotency_keys")
    request.app.state.counters["total_requests"] = 0
    request.app.state.counters["rejected_requests"] = 0
    request.app.state.events = []
    await redis_client.redis_delete_queue()
    return {"message": "Reset complete"}


@app.post("/verify-payment")
async def verify_payment(request: Request):
    """
    Verify that at least one payment gets approved: reset, create one order,
    wait for it to be confirmed, then return success/failure.
    """
    base = str(request.base_url).rstrip("/")
    timeout_sec = 15.0
    try:
        # 1. Reset so we have stock and empty queue
        await reset(request)
        # 2. Create one order via full HTTP path
        async with httpx.AsyncClient(timeout=10.0) as client:
            r = await client.post(
                f"{base}/orders",
                json={
                    "user_id": "verify_payment_user",
                    "product_id": 1,
                    "quantity": 1,
                    "idempotency_key": f"verify_payment:{__import__('time').time()}",
                },
            )
            r.raise_for_status()
        # 3. Wait for at least one confirmed order (payment approved)
        deadline = time.monotonic() + timeout_sec
        while time.monotonic() < deadline:
            stats = await database.get_stats()
            if stats.get("confirmed_orders", 0) >= 1:
                rev = stats.get("revenue") or 0
                return {
                    "success": True,
                    "message": "At least one payment approved.",
                    "confirmed_orders": stats["confirmed_orders"],
                    "revenue": float(rev),
                }
            await asyncio.sleep(0.5)
        stats = await database.get_stats()
        return {
            "success": False,
            "message": "No payment was confirmed within the timeout. Check terminal for [worker] logs.",
            "confirmed_orders": stats.get("confirmed_orders", 0),
            "revenue": float(stats.get("revenue") or 0),
        }
    except Exception as e:
        return JSONResponse(
            content={
                "success": False,
                "message": str(e),
                "confirmed_orders": 0,
                "revenue": 0.0,
            },
            status_code=500,
        )


# --- Demo: run edge-case tests from UI (same scenarios as pytest) ---

DEMO_SCENARIOS = [
    {
        "id": "consistency",
        "name": "Strict consistency (no oversell)",
        "description": "Fire 5,000 concurrent requests. Asserts confirmed ≤ 1,000 and stock ≥ 0. Full 100k test: ./scripts/test.sh",
    },
    {
        "id": "idempotency",
        "name": "Idempotency (no double charge)",
        "description": "Send same idempotency key 3× concurrently. Asserts exactly 1 order and 1 charge.",
    },
    {
        "id": "availability",
        "name": "High availability (storefront up when payment lags)",
        "description": "Hold payment in worker; check GET /products and POST /orders still respond; release hold and queue drains.",
    },
    {
        "id": "queue-resilience",
        "name": "Queue resilience (no orders lost)",
        "description": "Stop workers, queue 50 orders, restart workers. Asserts all 50 process (confirmed or failed), none lost.",
    },
]


async def _wait_for_queue_drain(timeout: float = 90.0) -> dict:
    """Poll until queue_length == 0; return final stats from DB + Redis."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        qlen = await redis_client.get_queue_length()
        if qlen == 0:
            stats = await database.get_stats()
            redis_stock = await redis_client.get_inventory_redis(1)
            return {**stats, "redis_stock": redis_stock, "queue_length": 0}
        await asyncio.sleep(0.5)
    stats = await database.get_stats()
    queue_length = await redis_client.get_queue_length()
    return {**stats, "redis_stock": await redis_client.get_inventory_redis(1), "queue_length": queue_length}


async def _wait_for_orders_processed(expected_total: int, timeout: float = 90.0) -> dict:
    """Poll until confirmed_orders + failed_orders == expected_total (all orders reached terminal state)."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        stats = await database.get_stats()
        done = stats["confirmed_orders"] + stats["failed_orders"]
        if done >= expected_total:
            qlen = await redis_client.get_queue_length()
            redis_stock = await redis_client.get_inventory_redis(1)
            return {**stats, "redis_stock": redis_stock, "queue_length": qlen}
        await asyncio.sleep(0.5)
    stats = await database.get_stats()
    qlen = await redis_client.get_queue_length()
    return {**stats, "redis_stock": await redis_client.get_inventory_redis(1), "queue_length": qlen}


@app.get("/demo/scenarios")
async def demo_list_scenarios():
    """List edge-case scenarios that can be run from the UI."""
    return {"scenarios": DEMO_SCENARIOS}


@app.post("/demo/run/{scenario_id}")
async def demo_run_scenario(scenario_id: str, request: Request):
    """
    Run one edge-case scenario (same logic as tests/test_nonfunctional.py).
    Returns {passed, message, details} for UI. Always returns JSON (never HTML).
    """
    passed = False
    message = ""
    details = {}

    try:
        base = str(request.base_url).rstrip("/")
        async with httpx.AsyncClient(base_url=base, timeout=120.0) as client:
            if scenario_id == "consistency":
                _r = await client.post("/reset")
                _r.raise_for_status()
                r = await client.post("/simulate", json={"total_users": 5_000})
                r.raise_for_status()
                stats = await _wait_for_queue_drain(timeout=90.0)
                confirmed = stats["confirmed_orders"]
                db_stock = stats["db_stock"]
                details = {"confirmed_orders": confirmed, "db_stock": db_stock}
                if confirmed <= 1000 and db_stock >= 0:
                    passed = True
                    message = f"Confirmed ≤ 1,000 ({confirmed}) and stock ≥ 0 ({db_stock}). No oversell."
                else:
                    message = f"Failed: confirmed={confirmed} (max 1000), db_stock={db_stock} (must be ≥ 0)."

            elif scenario_id == "idempotency":
                _r = await client.post("/reset")
                _r.raise_for_status()
                key = f"idem_demo_{int(time.time() * 1000)}"
                body = {"user_id": "user_idem", "product_id": 1, "quantity": 1, "idempotency_key": key}

                async def post_order():
                    return await client.post("/orders", json=body)

                results = await asyncio.gather(post_order(), post_order(), post_order())
                for resp in results:
                    if resp.status_code not in (200, 202):
                        details["responses"] = [r.status_code for r in results]
                        message = f"Unexpected status: {[r.status_code for r in results]}"
                        break
                else:
                    order_ids = {r.json().get("order_id") for r in results}
                    stats = await _wait_for_queue_drain(timeout=30.0)
                    total = stats["total_orders"]
                    confirmed = stats["confirmed_orders"]
                    failed = stats["failed_orders"]
                    details = {"total_orders": total, "confirmed_orders": confirmed, "failed_orders": failed}
                    # Idempotency: 3 requests with same key → 1 order, 1 payment attempt (confirmed or failed). No double charge.
                    if len(order_ids) == 1 and total == 1 and (confirmed + failed) == 1:
                        passed = True
                        message = "Same key 3× → 1 order, 1 payment attempt (confirmed or failed). No double charge."
                    else:
                        message = f"Expected 1 order and 1 payment; got total_orders={total}, confirmed={confirmed}, failed={failed}."

            elif scenario_id == "availability":
                _r = await client.post("/reset")
                _r.raise_for_status()
                _r = await client.post("/test/set-payment-timeout?enable=true")
                _r.raise_for_status()
                r1 = await client.post(
                    "/orders",
                    json={"user_id": "user_avail", "product_id": 1, "quantity": 1, "idempotency_key": f"avail_{int(time.time()*1000)}"},
                )
                if r1.status_code != 202:
                    message = f"First order failed: {r1.status_code}"
                else:
                    await asyncio.sleep(1.5)
                    r_prod = await client.get("/products")
                    r_ord = await client.post(
                        "/orders",
                        json={"user_id": "user_avail2", "product_id": 1, "quantity": 1, "idempotency_key": f"avail2_{int(time.time()*1000)}"},
                    )
                    _r = await client.post("/test/release-payment-hold")
                    _r.raise_for_status()
                    _r = await client.post("/test/set-payment-timeout?enable=false")
                    _r.raise_for_status()
                    stats = await _wait_for_queue_drain(timeout=30.0)
                    details = {"products_status": r_prod.status_code, "order_status": r_ord.status_code, "queue_length": stats["queue_length"]}
                    if r_prod.status_code == 200 and r_ord.status_code in (200, 202, 409) and stats["queue_length"] == 0:
                        passed = True
                        message = "Storefront stayed up during payment hold; queue drained after release."
                    else:
                        message = f"products={r_prod.status_code}, order={r_ord.status_code}, queue={stats['queue_length']}."

            elif scenario_id == "queue-resilience":
                _r = await client.post("/reset")
                _r.raise_for_status()
                _r = await client.post("/test/stop-workers")
                _r.raise_for_status()
                n = 50
                order_ids = set()
                for i in range(n):
                    r = await client.post(
                        "/orders",
                        json={"user_id": f"user_q{i}", "product_id": 1, "quantity": 1, "idempotency_key": f"q{i}_{int(time.time()*1000)}_{i}"},
                    )
                    r.raise_for_status()
                    if r.status_code == 202:
                        order_ids.add(r.json()["order_id"])
                if len(order_ids) != n:
                    message = f"Only {len(order_ids)} orders accepted (expected {n})."
                    details = {"accepted": len(order_ids)}
                else:
                    _r = await client.post("/test/start-workers")
                    _r.raise_for_status()
                    await asyncio.sleep(1.0)
                    await _wait_for_queue_drain(timeout=30.0)
                    stats = await _wait_for_orders_processed(n, timeout=90.0)
                    total = stats["total_orders"]
                    confirmed = stats["confirmed_orders"]
                    failed = stats["failed_orders"]
                    details = {"total_orders": total, "confirmed": confirmed, "failed": failed}
                    if total == n and confirmed + failed == n:
                        passed = True
                        message = f"All {n} orders processed (confirmed + failed); queue drained. None lost."
                    else:
                        message = f"queue={stats['queue_length']}, total={total}, confirmed+failed={confirmed}+{failed}."

            else:
                return {"passed": False, "message": f"Unknown scenario: {scenario_id}", "details": {}}

            return {"passed": passed, "message": message, "details": details}
    except Exception as e:
        return {"passed": False, "message": "Server error: " + str(e), "details": {}}


# --- Test endpoints (for non-functional proofs: availability, queue resilience) ---


@app.post("/test/set-payment-timeout")
async def test_set_payment_timeout(enable: bool = True):
    """Enable/disable payment timeout simulation (availability test)."""
    queue_worker.set_payment_simulate_timeout(enable)
    return {"message": f"Payment timeout simulation {'enabled' if enable else 'disabled'}"}


@app.post("/test/release-payment-hold")
async def test_release_payment_hold():
    """Release payment hold so workers can proceed (availability test)."""
    queue_worker.release_payment_hold()
    return {"message": "Payment hold released"}


@app.post("/test/stop-workers")
async def test_stop_workers():
    """Stop all worker tasks (queue resilience test)."""
    queue_worker.stop_workers()
    return {"message": "Workers stopped"}


@app.post("/test/start-workers")
async def test_start_workers():
    """Start 4 worker tasks again after stop (queue resilience test)."""
    queue_worker.start_workers()
    return {"message": "Workers started"}


# --- Admin: restock (refill inventory when sold out) ---

# Initial stock per product for restock (None = use TOTAL_STOCK env)
RESTOCK_DEFAULTS = {1: None, 2: 500, 3: 200, 4: 50}


@app.post("/admin/restock")
async def admin_restock():
    """Refill inventory to initial levels (does not clear orders or queue). Use when sold out to add stock again."""
    total_stock = int(os.getenv("TOTAL_STOCK", "1000"))
    pool = await database.get_db_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch("SELECT product_id FROM inventory")
        for row in rows:
            pid = row["product_id"]
            stock = RESTOCK_DEFAULTS.get(pid)
            if stock is None:
                stock = total_stock
            await redis_client.reset_inventory(pid, stock)
            await conn.execute("UPDATE inventory SET stock = $1, updated_at = NOW() WHERE product_id = $2", stock, pid)
    return {"message": "Inventory refilled", "products_updated": len(rows)}


# --- Admin (for availability test: pause/resume workers) ---


@app.post("/admin/pause-worker")
async def admin_pause_worker():
    """Pause order-processing workers (for availability test)."""
    queue_worker.stop_workers()
    return {"message": "Workers paused"}


@app.post("/admin/resume-worker")
async def admin_resume_worker():
    """Resume order-processing workers after pause."""
    queue_worker.start_workers()
    return {"message": "Workers resumed"}
