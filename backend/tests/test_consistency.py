"""
Consistency proof: fire 10k concurrent POST /orders, assert no oversell.
Run with server up: uvicorn app.main:app
  pytest tests/test_consistency.py -v -s
"""
import asyncio
import os
import time

import httpx
import pytest

BASE_URL = os.getenv("FLASH_SALE_BASE_URL", "http://localhost:8000")
SEMAPHORE = 200
NUM_REQUESTS = 10_000
DRAIN_TIMEOUT = 180
POLL_INTERVAL = 0.5


async def _one_order(client: httpx.AsyncClient, i: int) -> int:
    """POST /orders for user_i. Returns status_code (202 or 409 sold out)."""
    user_id = f"user_{i}"
    idempotency_key = f"{user_id}:item_1:{int(time.time() * 1000)}_{i}"
    try:
        r = await client.post(
            f"{BASE_URL}/orders",
            json={
                "user_id": user_id,
                "product_id": 1,
                "quantity": 1,
                "idempotency_key": idempotency_key,
            },
            timeout=30.0,
        )
        return r.status_code
    except Exception:
        return 0


@pytest.mark.asyncio
async def test_consistency():
    """Fire 10,000 concurrent POST /orders; assert confirmed <= 1000, stock >= 0."""
    async with httpx.AsyncClient(timeout=60.0) as client:
        # Reset so we have 1000 stock
        r = await client.post(f"{BASE_URL}/reset")
        r.raise_for_status()

        sem = asyncio.Semaphore(SEMAPHORE)

        async def limited(i: int):
            async with sem:
                return await _one_order(client, i)

        tasks = [limited(i) for i in range(NUM_REQUESTS)]
        results = await asyncio.gather(*tasks, return_exceptions=True)

    accepted = sum(1 for x in results if x == 202)
    rejected = sum(1 for x in results if x == 409)
    errors = sum(1 for x in results if isinstance(x, Exception))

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

    confirmed = stats["confirmed_orders"]
    redis_stock = stats["redis_stock"]
    db_stock = stats["db_stock"]

    assert confirmed <= 1000, f"Oversell: confirmed_orders={confirmed}"
    assert redis_stock >= 0, f"Redis stock negative: {redis_stock}"
    assert db_stock >= 0, f"DB stock negative: {db_stock}"

    oversells = max(0, confirmed - 1000)
    print()
    print("    PROOF 1 — CONSISTENCY")
    print(f"    Requests fired:    {NUM_REQUESTS:,}")
    print(f"    Accepted:          {accepted:,}")
    print(f"    Rejected:          {rejected:,}")
    print(f"    Final DB stock:    {db_stock}")
    print(f"    Oversells:         {oversells}  {'✅ PASS' if oversells == 0 else '❌ FAIL'}")
    print()
