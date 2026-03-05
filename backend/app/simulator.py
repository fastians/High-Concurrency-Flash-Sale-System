"""
Load simulation: fire 100k concurrent POST /orders requests.
"""
import asyncio
import time
import httpx

BASE_URL = "http://localhost:8000"
SEMAPHORE = 500


async def _one_request(client: httpx.AsyncClient, i: int, app_state: dict) -> tuple[int, int]:
    """POST /orders for user_i. Returns (status_code, 1 for 202 or 1 for 409 sold out)."""
    user_id = f"user_{i}"
    idempotency_key = f"{user_id}:item_1:{int(time.time())}"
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
        status = r.status_code
        if status == 202:
            app_state["total_requests"] = app_state.get("total_requests", 0) + 1
        elif status == 409:
            app_state["rejected_requests"] = app_state.get("rejected_requests", 0) + 1
        return status, 1
    except Exception:
        return 0, 0


async def run_simulation(total_users: int, app_state: dict) -> None:
    """
    Fire total_users concurrent HTTP requests to POST /orders.
    Updates app_state["total_requests"] and app_state["rejected_requests"].
    """
    sem = asyncio.Semaphore(SEMAPHORE)

    async def limited(i: int):
        async with sem:
            async with httpx.AsyncClient() as client:
                return await _one_request(client, i, app_state)

    tasks = [limited(i) for i in range(total_users)]
    results = await asyncio.gather(*tasks, return_exceptions=True)
    success = sum(1 for r in results if isinstance(r, tuple) and r[0] == 202)
    rejected = sum(1 for r in results if isinstance(r, tuple) and r[0] == 409)
    errors = sum(1 for r in results if isinstance(r, Exception))
    print(f"Simulation done: {success} accepted (202), {rejected} sold out (409), {errors} errors")
