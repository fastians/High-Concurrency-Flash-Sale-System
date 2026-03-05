"""
Background worker: pop orders from Redis queue, process payment, confirm or release.
"""
import asyncio
import random
from backend import database
from backend import redis_client
from backend import idempotency


async def process_order(order_data: dict) -> None:
    """
    Core order processing: DB deduct, simulate payment, confirm or release.
    """
    order_id = order_data["order_id"]
    product_id = order_data["product_id"]
    idempotency_key = order_data["idempotency_key"]
    amount = order_data.get("amount", 100)

    try:
        pool = await database.get_db_pool()
        async with pool.acquire() as conn:
            async with conn.transaction():
                ok = await database.deduct_inventory_db(product_id, conn)
                if not ok:
                    await database.update_order_status(order_id, "failed")
                    # Redis was already decremented at checkout; give it back
                    await redis_client.incr_inventory(product_id)
                    await idempotency.store_idempotency(
                        idempotency_key, 500, {"error": "sold_out", "order_id": order_id}
                    )
                    return
                await conn.execute(
                    "UPDATE orders SET status = $1, updated_at = NOW() WHERE id = $2",
                    "processing",
                    order_id,
                )

        # Simulate payment (outside transaction so we don't hold DB lock)
        await asyncio.sleep(0.3)
        payment_ok = random.random() > 0.05

        if payment_ok:
            await database.update_order_status(order_id, "confirmed")
            await idempotency.store_idempotency(
                idempotency_key,
                200,
                {"order_id": order_id, "status": "confirmed", "message": "Order confirmed"},
            )
        else:
            await database.update_order_status(order_id, "failed")
            # Give inventory back in DB
            async with pool.acquire() as conn:
                await database.increment_inventory_db(product_id, conn)
            await redis_client.incr_inventory(product_id)
            await idempotency.store_idempotency(
                idempotency_key,
                500,
                {"order_id": order_id, "status": "failed", "error": "payment_failed"},
            )
    except Exception as e:
        # On any error: try to release inventory so we don't leak stock
        try:
            await database.update_order_status(order_id, "failed")
            pool = await database.get_db_pool()
            async with pool.acquire() as conn:
                await database.increment_inventory_db(product_id, conn)
            await redis_client.incr_inventory(product_id)
        except Exception:
            pass


async def worker_loop() -> None:
    """Infinite loop: pop from queue, process_order in a task."""
    while True:
        try:
            item = await redis_client.pop_order_queue(timeout=1)
            if item is not None:
                asyncio.create_task(process_order(item))
        except asyncio.CancelledError:
            break
        except Exception:
            await asyncio.sleep(1)


def start_workers() -> None:
    """Start 4 concurrent worker_loop() coroutines as background tasks."""
    for _ in range(4):
        asyncio.create_task(worker_loop())
