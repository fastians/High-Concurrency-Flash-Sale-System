"""
Idempotency: check Redis first, then PostgreSQL. Store in both.
"""
import json
from backend import database
from backend import redis_client


async def check_idempotency(key: str) -> dict | None:
    """
    Check Redis first (fast path), then PostgreSQL idempotency_keys table.
    Returns {status_code, body} if found, None if not found.
    """
    cached = await redis_client.get_idempotency(key)
    if cached is not None:
        return {"status_code": cached["status"], "body": cached["body"]}

    pool = await database.get_db_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT response_status, response_body FROM idempotency_keys WHERE key = $1",
            key,
        )
    if row is None:
        return None
    body = json.loads(row["response_body"]) if isinstance(row["response_body"], str) else row["response_body"]
    return {"status_code": row["response_status"], "body": body}


async def store_idempotency(key: str, status_code: int, body: dict) -> None:
    """Store in Redis (fast, 24hr expiry) and PostgreSQL (durable)."""
    body_str = json.dumps(body) if not isinstance(body, str) else body
    await redis_client.store_idempotency(key, status_code, body if isinstance(body, dict) else body)

    pool = await database.get_db_pool()
    async with pool.acquire() as conn:
        await conn.execute("""
            INSERT INTO idempotency_keys (key, response_status, response_body)
            VALUES ($1, $2, $3)
            ON CONFLICT (key) DO UPDATE SET
                response_status = EXCLUDED.response_status,
                response_body = EXCLUDED.response_body
        """, key, status_code, body_str)
