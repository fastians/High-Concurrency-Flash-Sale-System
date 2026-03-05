"""
Database: PostgreSQL (with Docker) or SQLite (no Docker).
Set USE_SQLITE=1 or DATABASE_URL=sqlite:///... to run without Docker.
"""
import os
import re
import asyncio
from typing import Optional, Any

_pool: Any = None
_use_sqlite: Optional[bool] = None


def _use_sqlite_db() -> bool:
    global _use_sqlite
    if _use_sqlite is None:
        url = (os.getenv("DATABASE_URL") or "").lower()
        use = os.getenv("USE_SQLITE", "").lower() in ("1", "true", "yes")
        _use_sqlite = use or "sqlite" in url
    return _use_sqlite


# --- SQLite connection wrapper (asyncpg-like API) ---


def _sqlite_convert(sql: str) -> str:
    sql = sql.replace("NOW()", "datetime('now')")
    return re.sub(r"\$\d+", "?", sql)


class _SQLiteTransaction:
    """Async context manager for SQLite. No explicit BEGIN: aiosqlite starts an implicit
    transaction on first execute, so we only commit/rollback in __aexit__."""
    def __init__(self, conn):
        self._conn = conn

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        if exc_type is not None:
            await self._conn.rollback()
        else:
            await self._conn.commit()


class _SQLiteConn:
    """Wraps aiosqlite connection to match asyncpg-style execute/fetchrow/fetchval/fetch."""

    def __init__(self, conn):
        self._conn = conn

    def transaction(self):
        return _SQLiteTransaction(self._conn)

    async def execute(self, sql: str, *params):
        import aiosqlite
        sql = _sqlite_convert(sql)
        return await self._conn.execute(sql, params)

    async def fetchrow(self, sql: str, *params) -> Optional[dict]:
        import aiosqlite
        sql = _sqlite_convert(sql)
        cursor = await self._conn.execute(sql, params)
        row = await cursor.fetchone()
        if row is None:
            return None
        keys = [d[0] for d in cursor.description]
        return dict(zip(keys, row))

    async def fetchval(self, sql: str, *params) -> Any:
        row = await self.fetchrow(sql, *params)
        return list(row.values())[0] if row else None

    async def fetch(self, sql: str, *params) -> list:
        import aiosqlite
        sql = _sqlite_convert(sql)
        cursor = await self._conn.execute(sql, params)
        rows = await cursor.fetchall()
        keys = [d[0] for d in cursor.description]
        return [dict(zip(keys, r)) for r in rows]


class _SQLitePool:
    def __init__(self):
        self._conn = None
        self._lock = asyncio.Lock()

    async def init(self, path: str) -> None:
        import aiosqlite
        self._conn = await aiosqlite.connect(path)
        self._conn.row_factory = aiosqlite.Row

    def acquire(self):
        return _SQLitePoolContext(self._lock, self._conn)


class _SQLitePoolContext:
    def __init__(self, lock: asyncio.Lock, conn):
        self._lock = lock
        self._conn = conn

    async def __aenter__(self):
        await self._lock.acquire()
        return _SQLiteConn(self._conn)

    async def __aexit__(self, *args):
        self._lock.release()


async def get_db_pool():
    global _pool
    if _pool is not None:
        return _pool
    if _use_sqlite_db():
        import aiosqlite
        _pool = _SQLitePool()
        path = os.getenv("DATABASE_URL", "sqlite:///flash_sale.db").replace("sqlite:///", "").strip()
        if not path or path == "flash_sale.db":
            path = "flash_sale.db"
        await _pool.init(path)
        return _pool
    import asyncpg
    _pool = await asyncpg.create_pool(
        os.getenv("DATABASE_URL", "postgresql://flashsale:flashsale@localhost:5432/flashsale"),
        min_size=2,
        max_size=10,
        command_timeout=60,
    )
    return _pool


async def init_db() -> None:
    pool = await get_db_pool()
    if _use_sqlite_db():
        async with pool.acquire() as conn:
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS products (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    description TEXT,
                    price REAL NOT NULL,
                    created_at TEXT DEFAULT (datetime('now'))
                )
            """)
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS inventory (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    product_id INTEGER REFERENCES products(id),
                    stock INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT DEFAULT (datetime('now'))
                )
            """)
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS orders (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id TEXT NOT NULL,
                    product_id INTEGER REFERENCES products(id),
                    quantity INTEGER NOT NULL DEFAULT 1,
                    amount REAL NOT NULL,
                    status TEXT NOT NULL DEFAULT 'queued',
                    idempotency_key TEXT UNIQUE,
                    created_at TEXT DEFAULT (datetime('now')),
                    updated_at TEXT DEFAULT (datetime('now'))
                )
            """)
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS cart (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id TEXT NOT NULL,
                    product_id INTEGER REFERENCES products(id),
                    quantity INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT DEFAULT (datetime('now')),
                    UNIQUE(user_id, product_id)
                )
            """)
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS idempotency_keys (
                    key TEXT PRIMARY KEY,
                    response_status INTEGER NOT NULL,
                    response_body TEXT NOT NULL,
                    created_at TEXT DEFAULT (datetime('now')),
                    expires_at TEXT DEFAULT (datetime('now'))
                )
            """)
            row = await conn.fetchrow("SELECT COUNT(*) AS n FROM products")
            if row and row["n"] == 0:
                await conn.execute("""
                    INSERT INTO products (name, description, price) VALUES
                    ('Limited Edition Sneaker', 'Only 1,000 units. Flash sale price.', 100.00),
                    ('Wireless Earbuds Pro', 'Noise-cancelling. Limited stock.', 79.99),
                    ('Smart Watch', 'Track fitness, 24hr battery.', 149.00),
                    ('Canvas Backpack', 'Everyday carry. 50 available.', 39.99)
                """)
                for pid, qty in [(1, 1000), (2, 500), (3, 200), (4, 50)]:
                    await conn.execute("INSERT INTO inventory (product_id, stock) VALUES (?, ?)", pid, qty)
        return

    # PostgreSQL
    async with pool.acquire() as conn:
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS products (
                id SERIAL PRIMARY KEY,
                name TEXT NOT NULL,
                description TEXT,
                price NUMERIC(10,2) NOT NULL,
                created_at TIMESTAMP DEFAULT NOW()
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS inventory (
                id SERIAL PRIMARY KEY,
                product_id INTEGER REFERENCES products(id),
                stock INTEGER NOT NULL DEFAULT 0,
                updated_at TIMESTAMP DEFAULT NOW()
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS orders (
                id SERIAL PRIMARY KEY,
                user_id TEXT NOT NULL,
                product_id INTEGER REFERENCES products(id),
                quantity INTEGER NOT NULL DEFAULT 1,
                amount NUMERIC(10,2) NOT NULL,
                status TEXT NOT NULL DEFAULT 'queued',
                idempotency_key TEXT UNIQUE,
                created_at TIMESTAMP DEFAULT NOW(),
                updated_at TIMESTAMP DEFAULT NOW()
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS cart (
                id SERIAL PRIMARY KEY,
                user_id TEXT NOT NULL,
                product_id INTEGER REFERENCES products(id),
                quantity INTEGER NOT NULL DEFAULT 1,
                created_at TIMESTAMP DEFAULT NOW(),
                UNIQUE(user_id, product_id)
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS idempotency_keys (
                key TEXT PRIMARY KEY,
                response_status INTEGER NOT NULL,
                response_body TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT NOW(),
                expires_at TIMESTAMP DEFAULT NOW() + INTERVAL '24 hours'
            )
        """)
        row = await conn.fetchrow("SELECT COUNT(*) AS n FROM products")
        if row and row["n"] == 0:
            await conn.execute("""
                INSERT INTO products (name, description, price) VALUES
                ('Limited Edition Sneaker', 'Only 1,000 units. Flash sale price.', 100.00),
                ('Wireless Earbuds Pro', 'Noise-cancelling. Limited stock.', 79.99),
                ('Smart Watch', 'Track fitness, 24hr battery.', 149.00),
                ('Canvas Backpack', 'Everyday carry. 50 available.', 39.99)
            """)
            for pid, qty in [(1, 1000), (2, 500), (3, 200), (4, 50)]:
                await conn.execute("INSERT INTO inventory (product_id, stock) VALUES ($1, $2)", pid, qty)


async def get_product(id: int):
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        return await conn.fetchrow("SELECT * FROM products WHERE id = $1", id)


async def get_inventory(product_id: int) -> Optional[dict]:
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        return await conn.fetchrow("SELECT * FROM inventory WHERE product_id = $1", product_id)


async def get_all_inventory() -> list[tuple[int, int]]:
    """Return (product_id, stock) for every product. Used at startup to init Redis."""
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch("SELECT product_id, stock FROM inventory")
    return [(r["product_id"], r["stock"]) for r in rows]


async def deduct_inventory_db(product_id: int, conn) -> bool:
    if _use_sqlite_db():
        cursor = await conn.execute(
            "UPDATE inventory SET stock = stock - 1, updated_at = datetime('now') WHERE product_id = $1 AND stock > 0",
            product_id,
        )
        # aiosqlite Cursor: rowcount is set after execute
        return getattr(cursor, "rowcount", -1) > 0
    # PostgreSQL: use fetchval so we get a definite "did we update a row?"
    new_stock = await conn.fetchval(
        """
        UPDATE inventory SET stock = stock - 1, updated_at = NOW()
        WHERE product_id = $1 AND stock > 0
        RETURNING stock
        """,
        product_id,
    )
    return new_stock is not None


async def create_order(user_id: str, product_id: int, amount: float, idempotency_key: str, conn) -> int:
    if _use_sqlite_db():
        await conn.execute("""
            INSERT INTO orders (user_id, product_id, quantity, amount, status, idempotency_key)
            VALUES ($1, $2, 1, $3, 'queued', $4)
        """, user_id, product_id, amount, idempotency_key)
        return await conn.fetchval("SELECT last_insert_rowid()")
    import asyncpg
    return await conn.fetchval("""
        INSERT INTO orders (user_id, product_id, quantity, amount, status, idempotency_key)
        VALUES ($1, $2, 1, $3, 'queued', $4)
        RETURNING id
    """, user_id, product_id, amount, idempotency_key)


async def update_order_status(order_id: int, status: str) -> None:
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        await conn.execute("UPDATE orders SET status = $1, updated_at = NOW() WHERE id = $2", status, order_id)


async def get_order(order_id: int):
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        return await conn.fetchrow("SELECT * FROM orders WHERE id = $1", order_id)


async def get_order_id_by_idempotency_key(idempotency_key: str) -> Optional[int]:
    """Return order id if an order with this idempotency_key exists (for race handling)."""
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        return await conn.fetchval("SELECT id FROM orders WHERE idempotency_key = $1", idempotency_key)


async def get_stats() -> dict:
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        inv = await conn.fetchrow("SELECT stock FROM inventory WHERE product_id = 1")
        db_stock = inv["stock"] if inv else 0
        total = await conn.fetchval("SELECT COUNT(*) FROM orders")
        confirmed = await conn.fetchval("SELECT COUNT(*) FROM orders WHERE status = 'confirmed'")
        failed = await conn.fetchval("SELECT COUNT(*) FROM orders WHERE status = 'failed'")
        queued = await conn.fetchval("SELECT COUNT(*) FROM orders WHERE status IN ('queued', 'processing')")
        revenue = await conn.fetchval("SELECT COALESCE(SUM(amount), 0) FROM orders WHERE status = 'confirmed'")
    return {
        "db_stock": db_stock,
        "total_orders": total or 0,
        "confirmed_orders": confirmed or 0,
        "failed_orders": failed or 0,
        "queued_orders": queued or 0,
        "revenue": float(revenue) if revenue is not None else 0.0,
    }


async def add_to_cart(user_id: str, product_id: int, quantity: int) -> None:
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        await conn.execute("""
            INSERT INTO cart (user_id, product_id, quantity) VALUES ($1, $2, $3)
            ON CONFLICT (user_id, product_id) DO UPDATE SET quantity = cart.quantity + $3
        """, user_id, product_id, quantity)


async def get_cart(user_id: str) -> list:
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch("""
            SELECT c.product_id, c.quantity, p.name, p.price
            FROM cart c JOIN products p ON p.id = c.product_id
            WHERE c.user_id = $1
        """, user_id)
    return [dict(r) for r in rows]


async def increment_inventory_db(product_id: int, conn) -> None:
    if _use_sqlite_db():
        await conn.execute(
            "UPDATE inventory SET stock = stock + 1, updated_at = datetime('now') WHERE product_id = $1",
            product_id,
        )
        return
    import asyncpg
    await conn.execute("UPDATE inventory SET stock = stock + 1, updated_at = NOW() WHERE product_id = $1", product_id)
