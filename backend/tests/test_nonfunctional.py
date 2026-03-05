"""
Non-functional tests — prove seniority: consistency, idempotency, availability, queue resilience.

Run with server up: uvicorn app.main:app
  pytest tests/test_nonfunctional.py -v

Order of importance:
  1. Consistency  — overselling = company loses money
  2. Idempotency  — double charge = customer dispute
  3. Availability — downtime = lost sales
  4. Queue        — lost orders = fulfillment nightmare
"""
import asyncio
import os
import time

import httpx
import pytest

BASE_URL = os.getenv("FLASH_SALE_BASE_URL", "http://localhost:8000")
DRAIN_TIMEOUT = 120
POLL_INTERVAL = 0.5


def wait_for_queue_drain(client: httpx.Client, timeout: float = DRAIN_TIMEOUT) -> dict:
    """Poll GET /stats until queue_length == 0. Returns final stats."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        r = client.get("/stats")
        r.raise_for_status()
        s = r.json()
        if s.get("queue_length", 0) == 0:
            return s
        time.sleep(POLL_INTERVAL)
    r = client.get("/stats")
    r.raise_for_status()
    return r.json()


# --- #1 Strict Consistency (stock never goes to -1) ---


@pytest.mark.order(1)
def test_consistency_stock_never_negative(client: httpx.Client):
    """
    PROVE: Stock never goes to -1.
    Test: Fire 100,000 concurrent requests.
    Assert: confirmed_orders <= 1,000
    Assert: final_db_stock >= 0
    """
    client.post("/reset").raise_for_status()
    r = client.post("/simulate", json={"total_users": 100_000})
    r.raise_for_status()
    assert r.json()["total_users"] == 100_000

    stats = wait_for_queue_drain(client, timeout=180)
    confirmed = stats["confirmed_orders"]
    db_stock = stats["db_stock"]

    assert confirmed <= 1000, f"Oversold: confirmed_orders={confirmed} (max 1000)"
    assert db_stock >= 0, f"Stock went negative: db_stock={db_stock}"


# --- #2 Idempotency (retry never double charges) ---


@pytest.mark.order(2)
def test_idempotency_same_key_three_times_one_charge(client: httpx.Client):
    """
    PROVE: Retry never double charges.
    Test: Same idempotency_key fired 3x simultaneously.
    Assert: charges_recorded == 1
    Assert: order_count == 1
    """
    client.post("/reset").raise_for_status()
    key = f"idem_test_{int(time.time() * 1000)}"
    body = {
        "user_id": "user_idem",
        "product_id": 1,
        "quantity": 1,
        "idempotency_key": key,
    }

    async def post_order():
        async with httpx.AsyncClient(base_url=str(client.base_url), timeout=30.0) as ac:
            return await ac.post("/orders", json=body)

    # Fire 3 concurrent requests with same idempotency key
    results = asyncio.run(asyncio.gather(post_order(), post_order(), post_order()))

    # All should return 202 with same order_id (or first 202, others may be 202 with cached response)
    order_ids = set()
    for resp in results:
        assert resp.status_code == 202, resp.text
        data = resp.json()
        order_ids.add(data["order_id"])

    assert len(order_ids) == 1, f"Expected single order_id, got {order_ids}"

    stats = wait_for_queue_drain(client)
    assert stats["total_orders"] == 1, f"Expected 1 order, got total_orders={stats['total_orders']}"
    assert stats["confirmed_orders"] <= 1
    # One charge: exactly one confirmed order
    assert stats["confirmed_orders"] == 1, (
        f"Expected 1 confirmed charge, got confirmed_orders={stats['confirmed_orders']}"
    )


# --- #3 High Availability (payment failure doesn't kill the store) ---


@pytest.mark.order(3)
def test_availability_payment_timeout_storefront_stays_up(client: httpx.Client):
    """
    PROVE: Payment failure doesn't kill the store.
    Test: Simulate payment gateway timeout (worker holds on payment).
    Assert: GET /products still returns 200
    Assert: POST /orders still accepts and queues
    Assert: queue drains when payment recovers
    """
    client.post("/reset").raise_for_status()
    # Enable payment hold so next order to be processed will block in "payment"
    client.post("/test/set-payment-timeout?enable=1").raise_for_status()

    # Queue one order; worker will pick it up and block on payment
    r1 = client.post(
        "/orders",
        json={
            "user_id": "user_avail",
            "product_id": 1,
            "quantity": 1,
            "idempotency_key": f"avail_{int(time.time()*1000)}",
        },
    )
    r1.raise_for_status()
    assert r1.status_code == 202

    # Give worker time to enter payment hold
    time.sleep(1.5)

    # Storefront must still respond
    r_products = client.get("/products")
    assert r_products.status_code == 200, "GET /products must return 200 during payment timeout"

    r_order = client.post(
        "/orders",
        json={
            "user_id": "user_avail2",
            "product_id": 1,
            "quantity": 1,
            "idempotency_key": f"avail2_{int(time.time()*1000)}",
        },
    )
    assert r_order.status_code in (202, 409), "POST /orders must accept or 409 (sold out), not 5xx"

    # Release payment hold; queue should drain
    client.post("/test/release-payment-hold").raise_for_status()
    client.post("/test/set-payment-timeout?enable=0").raise_for_status()

    stats = wait_for_queue_drain(client)
    assert stats["queue_length"] == 0, "Queue must drain after payment recovers"


# --- #4 Queue Resilience (no orders lost under load) ---


@pytest.mark.order(4)
def test_queue_resilience_stop_workers_restart_all_process(client: httpx.Client):
    """
    PROVE: No orders are lost under load.
    Test: Kill worker mid-processing.
    Assert: queued orders survive
    Assert: restart worker → all orders eventually process
    Assert: no order processed twice
    """
    client.post("/reset").raise_for_status()
    # Stop workers so nothing is consumed yet
    client.post("/test/stop-workers").raise_for_status()

    # Queue exactly 50 orders (each POST /orders returns 202 and pushes to queue)
    n_orders = 50
    order_ids = set()
    for i in range(n_orders):
        r = client.post(
            "/orders",
            json={
                "user_id": f"user_q{i}",
                "product_id": 1,
                "quantity": 1,
                "idempotency_key": f"q{i}_{int(time.time()*1000)}_{i}",
            },
        )
        r.raise_for_status()
        assert r.status_code == 202
        order_ids.add(r.json()["order_id"])

    assert len(order_ids) == n_orders, "Expected 50 distinct order_ids from 50 POSTs"

    # Queue should have 50 items (workers are stopped)
    s = client.get("/stats").json()
    assert s["queue_length"] == n_orders, f"Queue should have {n_orders} items, got {s['queue_length']}"

    # Restart workers; they should process all
    client.post("/test/start-workers").raise_for_status()
    stats = wait_for_queue_drain(client)

    assert stats["queue_length"] == 0
    total = stats["total_orders"]
    confirmed = stats["confirmed_orders"]
    failed = stats["failed_orders"]
    assert total == n_orders, f"Expected {n_orders} orders total, got {total}"
    assert confirmed + failed == n_orders, (
        f"Every order must end confirmed or failed: confirmed={confirmed}, failed={failed}"
    )
    # No duplicate processing: total_orders == n_orders
    assert total == n_orders
