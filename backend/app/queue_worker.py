"""
Background worker: pop orders from Redis queue, process payment, confirm or release.
"""
import asyncio
import logging
import os
import random
from app import database
logger = logging.getLogger(__name__)
from app import redis_client
from app import idempotency

# Test hooks: payment hold (availability test) and worker task tracking (resilience test)
_payment_hold_event: asyncio.Event | None = None
_worker_tasks: list[asyncio.Task] = []
_payment_simulate_timeout: bool = False


def set_payment_simulate_timeout(enable: bool) -> None:
    """Turn payment timeout simulation on/off (for availability test)."""
    global _payment_simulate_timeout
    _payment_simulate_timeout = enable


def _get_payment_hold_event() -> asyncio.Event:
    global _payment_hold_event
    if _payment_hold_event is None:
        _payment_hold_event = asyncio.Event()
        _payment_hold_event.set()
    return _payment_hold_event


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
                    print(f"[worker] order_id={order_id} deduct_inventory_db failed (no stock?)", flush=True)
                    # Use same conn to avoid deadlock (e.g. SQLite single-connection pool)
                    await conn.execute(
                        "UPDATE orders SET status = $1, updated_at = NOW() WHERE id = $2",
                        "failed",
                        order_id,
                    )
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
        if _payment_simulate_timeout or os.getenv("PAYMENT_SIMULATE_TIMEOUT") == "1":
            _get_payment_hold_event().clear()
            await _get_payment_hold_event().wait()
        await asyncio.sleep(0.3)
        # Default: 0% payment failure. Set PAYMENT_FAILURE_RATE=0.05 for 5% random failures (demo).
        try:
            rate = float(os.getenv("PAYMENT_FAILURE_RATE", "0") or "0")
        except (ValueError, TypeError):
            rate = 0.0
        rate = max(0.0, min(1.0, rate))
        payment_ok = random.random() > rate
        if not payment_ok:
            logger.info("order_id=%s payment failed (simulated, rate=%.2f)", order_id, rate)

        if payment_ok:
            await database.update_order_status(order_id, "confirmed")
            await idempotency.store_idempotency(
                idempotency_key,
                200,
                {"order_id": order_id, "status": "confirmed", "message": "Order confirmed"},
            )
            print(f"[worker] Payment approved order_id={order_id} amount={amount}", flush=True)
        else:
            # Random payment failure (PAYMENT_FAILURE_RATE)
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
        logger.exception("process_order failed for order_id=%s: %s", order_id, e)
        print(f"[worker] process_order failed order_id={order_id}: {e!r}", flush=True)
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
    global _worker_tasks
    try:
        rate = float(os.getenv("PAYMENT_FAILURE_RATE", "0") or "0")
    except (ValueError, TypeError):
        rate = 0.0
    rate = max(0.0, min(1.0, rate))
    logger.info("payment failure rate=%.0f%% (set PAYMENT_FAILURE_RATE=0 to ensure all succeed)", rate * 100)
    for _ in range(4):
        t = asyncio.create_task(worker_loop())
        _worker_tasks.append(t)


def stop_workers() -> None:
    """Cancel all worker tasks (for tests: queue resilience)."""
    global _worker_tasks
    for t in _worker_tasks:
        t.cancel()
    _worker_tasks.clear()


def release_payment_hold() -> None:
    """Release payment hold so workers can proceed (for tests: availability)."""
    _get_payment_hold_event().set()
