"""
Idempotency proof: same idempotency_key 10 times simultaneously → 1 order.
Run with server up: uvicorn app.main:app
  pytest tests/test_idempotency.py -v -s
"""
import asyncio
import os
import time

import httpx
import pytest

BASE_URL = os.getenv("FLASH_SALE_BASE_URL", "http://localhost:8000")
DRAIN_TIMEOUT = 60
POLL_INTERVAL = 0.5


@pytest.mark.asyncio
async def test_idempotency():
    """Same idempotency_key 10x simultaneously → only 1 order, same order_id for all."""
    async with httpx.AsyncClient(timeout=30.0) as client:
        r = await client.post(f"{BASE_URL}/reset")
        r.raise_for_status()

        idempotency_key = f"idem_proof_{int(time.time() * 1000)}"
        body = {
            "user_id": "user_idem",
            "product_id": 1,
            "quantity": 1,
            "idempotency_key": idempotency_key,
        }

        async def post_once():
            return await client.post(f"{BASE_URL}/orders", json=body)

        # Fire 10 concurrent requests with the same key
        results = await asyncio.gather(*[post_once() for _ in range(10)])

    order_ids = []
    for resp in results:
        assert resp.status_code == 202, resp.text
        data = resp.json()
        order_ids.append(data["order_id"])

    assert len(set(order_ids)) == 1, f"Expected single order_id, got {set(order_ids)}"
    unique_order_id = order_ids[0]

    # Wait for queue to drain
    deadline = time.monotonic() + DRAIN_TIMEOUT
    async with httpx.AsyncClient(timeout=10.0) as client:
        while time.monotonic() < deadline:
            r = await client.get(f"{BASE_URL}/stats")
            r.raise_for_status()
            s = r.json()
            if s.get("queue_length", 0) == 0:
                break
            await asyncio.sleep(POLL_INTERVAL)
        r = await client.get(f"{BASE_URL}/stats")
        r.raise_for_status()
        stats = r.json()

    total_orders = stats["total_orders"]
    assert total_orders == 1, f"Expected 1 order in DB, got {total_orders}"
    duplicate_charges = max(0, total_orders - 1)

    print()
    print("    PROOF 2 — IDEMPOTENCY")
    print(f"    Requests with same key:  10")
    print(f"    Orders created:          {total_orders}")
    print(f"    Duplicate charges:       {duplicate_charges}  ✅ PASS")
    print()
