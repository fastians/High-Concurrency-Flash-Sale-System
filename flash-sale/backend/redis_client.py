"""
Redis connection and inventory/queue/cart/idempotency helpers.
Uses in-memory storage when REDIS_URL is empty or 'memory' (no Docker).
"""
import asyncio
import json
import os
from collections import deque
from typing import Optional, Any

ORDER_QUEUE = "order_queue"

# In-memory backend when no Redis
_use_memory: Optional[bool] = None
_memory: dict = {}
_memory_queue: deque = deque()
_memory_lock: asyncio.Lock = asyncio.Lock()

_redis_client = None


def _use_memory_store() -> bool:
    global _use_memory
    if _use_memory is None:
        url = (os.getenv("REDIS_URL") or "").strip().lower()
        _use_memory = url in ("", "memory", "none")
    return _use_memory


async def get_redis():
    """Returns Redis client or None when using memory store (callers use redis_* helpers)."""
    if _use_memory_store():
        return None
    global _redis_client
    if _redis_client is None:
        import redis.asyncio as redis
        _redis_client = redis.from_url(
            os.getenv("REDIS_URL", "redis://localhost:6379"),
            decode_responses=True,
        )
    return _redis_client


async def init_inventory(product_id: int, stock: int) -> None:
    if _use_memory_store():
        async with _memory_lock:
            _memory[f"inventory:{product_id}"] = stock
        return
    r = await get_redis()
    await r.set(f"inventory:{product_id}", stock)


async def decrement_inventory(product_id: int) -> int:
    key = f"inventory:{product_id}"
    if _use_memory_store():
        async with _memory_lock:
            val = _memory.get(key, 0)
            if isinstance(val, str):
                val = int(val)
            val -= 1
            if val < 0:
                return -1
            _memory[key] = val
            return val
    r = await get_redis()
    pipe = r.pipeline()
    pipe.decr(key)
    results = await pipe.execute()
    new_val = results[0]
    if new_val < 0:
        await r.incr(key)
        return -1
    return new_val


async def get_inventory_redis(product_id: int) -> int:
    key = f"inventory:{product_id}"
    if _use_memory_store():
        async with _memory_lock:
            val = _memory.get(key, 0)
        return int(val) if val is not None else 0
    r = await get_redis()
    val = await r.get(key)
    return int(val) if val is not None else 0


async def reset_inventory(product_id: int, stock: int) -> None:
    key = f"inventory:{product_id}"
    if _use_memory_store():
        async with _memory_lock:
            _memory[key] = stock
        return
    r = await get_redis()
    await r.set(key, stock)


async def push_order_queue(order_data: dict) -> None:
    if _use_memory_store():
        async with _memory_lock:
            _memory_queue.appendleft(json.dumps(order_data))
        return
    r = await get_redis()
    await r.lpush(ORDER_QUEUE, json.dumps(order_data))


async def pop_order_queue(timeout: int = 1) -> Optional[dict]:
    if _use_memory_store():
        async with _memory_lock:
            if _memory_queue:
                return json.loads(_memory_queue.pop())
        await asyncio.sleep(min(1, timeout))
        return None
    r = await get_redis()
    result = await r.brpop(ORDER_QUEUE, timeout=timeout)
    if result is None:
        return None
    _, data = result
    return json.loads(data)


async def get_queue_length() -> int:
    if _use_memory_store():
        async with _memory_lock:
            return len(_memory_queue)
    r = await get_redis()
    return await r.llen(ORDER_QUEUE)


async def set_cart(user_id: str, cart_data: Any) -> None:
    key = f"cart:{user_id}"
    if _use_memory_store():
        async with _memory_lock:
            _memory[key] = json.dumps(cart_data)
        return
    r = await get_redis()
    await r.set(key, json.dumps(cart_data), ex=3600)


async def get_cart_redis(user_id: str) -> Optional[dict]:
    key = f"cart:{user_id}"
    if _use_memory_store():
        async with _memory_lock:
            data = _memory.get(key)
        return json.loads(data) if data else None
    r = await get_redis()
    data = await r.get(key)
    return json.loads(data) if data else None


async def store_idempotency(key: str, status: int, body: dict) -> None:
    key = f"idempotency:{key}"
    if _use_memory_store():
        async with _memory_lock:
            _memory[key] = json.dumps({"status": status, "body": body})
        return
    r = await get_redis()
    await r.set(key, json.dumps({"status": status, "body": body}), ex=86400)


async def get_idempotency(key: str) -> Optional[dict]:
    key = f"idempotency:{key}"
    if _use_memory_store():
        async with _memory_lock:
            data = _memory.get(key)
        return json.loads(data) if data else None
    r = await get_redis()
    data = await r.get(key)
    return json.loads(data) if data else None


async def incr_inventory(product_id: int) -> None:
    key = f"inventory:{product_id}"
    if _use_memory_store():
        async with _memory_lock:
            val = _memory.get(key, 0)
            if isinstance(val, str):
                val = int(val)
            _memory[key] = val + 1
        return
    r = await get_redis()
    await r.incr(key)


async def redis_delete_queue() -> None:
    """Clear order queue (for reset/simulate)."""
    if _use_memory_store():
        async with _memory_lock:
            _memory_queue.clear()
        return
    r = await get_redis()
    await r.delete(ORDER_QUEUE)
