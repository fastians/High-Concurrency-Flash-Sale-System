"""
FastAPI app: catalog, cart, checkout, orders, stats, simulate, reset.
"""
import asyncio
import os
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

from backend import database
from backend import redis_client
from backend import idempotency
from backend import queue_worker
from backend.simulator import run_simulation

load_dotenv()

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
    product_id = 1
    stock = int(os.getenv("TOTAL_STOCK", "1000"))
    await redis_client.init_inventory(product_id, stock)
    queue_worker.start_workers()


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
    path = Path(__file__).parent.parent / "frontend" / "index.html"
    return FileResponse(path)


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
            status_code=429,
        )

    price = float(os.getenv("ITEM_PRICE", "100"))
    amount = price * body.quantity

    pool = await database.get_db_pool()
    async with pool.acquire() as conn:
        order_id = await database.create_order(
            body.user_id, body.product_id, amount, body.idempotency_key, conn
        )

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
    sale_active = redis_stock > 0 or queue_length > 0
    return {
        "redis_stock": redis_stock,
        "db_stock": db_stats["db_stock"],
        "queue_length": queue_length,
        "total_orders": db_stats["total_orders"],
        "confirmed_orders": db_stats["confirmed_orders"],
        "failed_orders": db_stats["failed_orders"],
        "queued_orders": db_stats["queued_orders"],
        "total_requests": total_requests,
        "rejected_requests": rejected_requests,
        "revenue": db_stats["revenue"],
        "sale_active": sale_active,
    }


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


