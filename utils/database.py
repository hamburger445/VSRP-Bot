import asyncio
import logging
import sqlite3
from contextlib import asynccontextmanager
from dataclasses import dataclass
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

import asyncpg

from utils.core import get_database_url, load_config
from utils.schema import COLUMN_MIGRATIONS, SCHEMA_STATEMENTS

log = logging.getLogger("wcrp_bot.db")

_pool: asyncpg.Pool | None = None
_db: "Database | None" = None
_pool_lock = asyncio.Lock()
_schema_initialized = False

_TRANSIENT_DB_ERRORS = (
    asyncpg.ConnectionDoesNotExistError,
    asyncpg.InterfaceError,
    asyncpg.PostgresConnectionError,
    asyncpg.InternalClientError,
    ConnectionResetError,
    TimeoutError,
    asyncio.TimeoutError,
    OSError,
)


class DatabaseTimeoutError(Exception):
    pass


class DatabaseError(Exception):
    pass


def _normalize_url(url: str) -> str:
    parsed = urlparse(url)
    scheme = "postgresql" if parsed.scheme in {"postgres", "postgresql"} else parsed.scheme
    params = parse_qs(parsed.query, keep_blank_values=True)
    params.pop("channel_binding", None)
    if "sslmode" not in params:
        params["sslmode"] = ["require"]
    new_query = urlencode({k: v[0] for k, v in params.items()})
    return urlunparse(parsed._replace(scheme=scheme, query=new_query))


def _query_timeout() -> float | None:
    raw = load_config().get("database", {}).get("query_timeout_seconds", 0)
    if raw is None or raw == 0:
        return None
    return float(raw)


def _pool_timeout(key: str, default: int | None) -> float | None:
    raw = load_config().get("database", {}).get(key, default)
    if raw is None or raw == 0:
        return None
    return float(raw)


def _acquire_timeout() -> float:
    raw = load_config().get("database", {}).get("acquire_timeout_seconds", 10)
    return float(raw or 10)


_SCHEMA_VERSION = 6


def _to_pg_placeholders(query: str) -> str:
    if "?" not in query:
        return query
    parts = query.split("?")
    return parts[0] + "".join(f"${i}{part}" for i, part in enumerate(parts[1:], 1))


@dataclass
class ExecuteResult:
    rowcount: int


class Database:
    def __init__(self, pool: asyncpg.Pool):
        self._pool = pool

    async def _execute_with_retry(self, runner):
        from utils.github_db import github_enabled

        last_exc: Exception | None = None
        using_github = github_enabled()
        for attempt in range(2):
            try:
                timeout = None if using_github else _query_timeout()
                coro = runner(self._pool)
                if timeout:
                    return await asyncio.wait_for(coro, timeout=timeout)
                return await coro
            except _TRANSIENT_DB_ERRORS as exc:
                last_exc = exc
                if using_github:
                    log.warning("GitHub database request failed: %s", exc or type(exc).__name__)
                    raise DatabaseError(str(exc) or type(exc).__name__) from exc
                if attempt == 0:
                    db = await _reconnect_pool()
                    self._pool = db._pool
                    continue
                log.warning("Database unavailable after retry: %s", exc or type(exc).__name__)
                raise DatabaseError(str(exc) or type(exc).__name__) from exc
            except asyncio.TimeoutError as exc:
                raise DatabaseTimeoutError(f"Query exceeded {_query_timeout()}s") from exc
            except sqlite3.Error as exc:
                log.exception("Database query failed")
                raise DatabaseError(str(exc)) from exc
            except asyncpg.PostgresError as exc:
                log.exception("PostgreSQL error")
                raise DatabaseError(str(exc)) from exc
        if last_exc:
            raise DatabaseError(str(last_exc) or type(last_exc).__name__) from last_exc
        raise DatabaseError("Database query failed")

    async def execute_fetchone(self, query: str, params: tuple = ()) -> dict | None:
        query = _to_pg_placeholders(query)

        async def _run(pool: asyncpg.Pool):
            async with pool.acquire(timeout=_acquire_timeout()) as conn:
                row = await conn.fetchrow(query, *params)
                return dict(row) if row else None

        return await self._execute_with_retry(_run)

    async def execute_fetchall(self, query: str, params: tuple = ()) -> list[dict]:
        query = _to_pg_placeholders(query)

        async def _run(pool: asyncpg.Pool):
            async with pool.acquire(timeout=_acquire_timeout()) as conn:
                rows = await conn.fetch(query, *params)
                return [dict(row) for row in rows]

        return await self._execute_with_retry(_run)

    async def execute(self, query: str, params: tuple = ()) -> ExecuteResult:
        query = _to_pg_placeholders(query)

        async def _run(pool: asyncpg.Pool):
            async with pool.acquire(timeout=_acquire_timeout()) as conn:
                status = await conn.execute(query, *params)
                if isinstance(status, dict):
                    return ExecuteResult(rowcount=1)
                parts = str(status).split()
                count = int(parts[-1]) if parts and parts[-1].isdigit() else 0
                return ExecuteResult(rowcount=count)

        return await self._execute_with_retry(_run)

    async def commit(self) -> None:
        pass


async def reset_pool() -> None:
    global _pool, _db
    async with _pool_lock:
        if _pool is not None:
            try:
                await _pool.close()
            except Exception as exc:
                log.warning("Error closing database pool: %s", exc)
        _pool = None
        _db = None


async def _create_pool(*, initialize_schema: bool) -> tuple[asyncpg.Pool, Database]:
    cfg = load_config().get("database", {})
    url = _normalize_url(get_database_url())
    pool = await asyncpg.create_pool(
        url,
        min_size=cfg.get("pool_min", 1),
        max_size=cfg.get("pool_max", 3),
        command_timeout=_pool_timeout("command_timeout_seconds", 5),
        timeout=_pool_timeout("connect_timeout_seconds", 10),
        max_inactive_connection_lifetime=300,
        max_queries=5000,
        statement_cache_size=20,
    )
    if initialize_schema:
        await init_tables(pool)
    else:
        async with pool.acquire(timeout=_acquire_timeout()) as conn:
            await conn.fetchval("SELECT 1")
    return pool, Database(pool)


async def _reconnect_pool() -> Database:
    """Single-flight pool recreate after a transient connection failure."""
    global _pool, _db, _schema_initialized
    from utils.github_db import github_enabled

    if github_enabled() and _db is not None:
        return _db
    async with _pool_lock:
        if _db is not None and _pool is not None:
            try:
                async with _pool.acquire(timeout=_acquire_timeout()) as conn:
                    await conn.fetchval("SELECT 1")
                return _db
            except _TRANSIENT_DB_ERRORS:
                pass

        log.warning("Database connection lost, reconnecting pool")
        old_pool = _pool
        _pool = None
        if old_pool is not None:
            try:
                await old_pool.close()
            except Exception as exc:
                log.warning("Error closing database pool: %s", exc)

        try:
            new_pool, _ = await _create_pool(initialize_schema=not _schema_initialized)
        except Exception as exc:
            log.error("PostgreSQL reconnect failed: %r", exc)
            raise
        _pool = new_pool
        if _db is None:
            _db = Database(new_pool)
        else:
            _db._pool = new_pool
        if not _schema_initialized:
            _schema_initialized = True
        log.info("PostgreSQL pool reconnected")
        return _db


class GithubPool:
    """asyncpg-like pool that runs SQL against the GitHub JSON store."""

    @asynccontextmanager
    async def acquire(self, timeout: float | None = None):
        from utils.github_db import github_connection

        async with github_connection() as conn:
            yield conn

    async def close(self) -> None:
        from utils.github_db import cancel_flush, persist

        await cancel_flush()
        await persist()


async def get_db() -> Database:
    global _pool, _db, _schema_initialized
    if _db is not None:
        return _db
    async with _pool_lock:
        if _db is None:
            from utils.github_db import github_enabled

            if github_enabled():
                from utils.github_db import warm

                _pool = GithubPool()
                _db = Database(_pool)
                _schema_initialized = True
                await warm()
                log.info("GitHub JSON database ready")
            else:
                _pool, _db = await _create_pool(initialize_schema=True)
                _schema_initialized = True
                log.info("PostgreSQL pool ready")
    return _db


async def close_db() -> None:
    await reset_pool()


async def init_tables(pool: asyncpg.Pool) -> None:
    async with pool.acquire(timeout=_acquire_timeout()) as conn:
        for stmt in SCHEMA_STATEMENTS:
            await conn.execute(stmt)
        await _migrate_legacy(conn)


async def _add_column_if_missing(
    conn: asyncpg.Connection, table: str, column: str, definition: str
) -> None:
    try:
        await conn.execute(
            f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {column} {definition}"
        )
    except asyncpg.PostgresError as exc:
        log.warning("Could not add column %s.%s: %s", table, column, exc)


async def _migrate_legacy(conn: asyncpg.Connection) -> None:
    """Add missing columns and migrate old table names."""
    for table, column, definition in COLUMN_MIGRATIONS:
        table_exists = await conn.fetchval(
            """
            SELECT EXISTS (
                SELECT 1 FROM information_schema.tables
                WHERE table_schema = 'public' AND table_name = $1
            )
            """,
            table,
        )
        if table_exists:
            await _add_column_if_missing(conn, table, column, definition)

    log.info("Database column migrations complete")

    has_bot_state = await conn.fetchval(
        """
        SELECT EXISTS (
            SELECT 1 FROM information_schema.tables
            WHERE table_schema = 'public' AND table_name = 'bot_state'
        )
        """
    )
    if has_bot_state:
        current = await conn.fetchval(
            "SELECT value FROM bot_state WHERE key = 'schema_version'"
        )
        if current and int(current) >= _SCHEMA_VERSION:
            return

    shop_exists = await conn.fetchval(
        """
        SELECT EXISTS (
            SELECT 1 FROM information_schema.tables
            WHERE table_schema = 'public' AND table_name = 'shop_items'
        )
        """
    )
    if shop_exists:
        await conn.execute(
            """
            DO $$ BEGIN
                ALTER TABLE shop_items ADD CONSTRAINT shop_items_item_key_key UNIQUE (item_key);
            EXCEPTION
                WHEN duplicate_object THEN NULL;
                WHEN duplicate_table THEN NULL;
            END $$
            """
        )

    users_exists = await conn.fetchval(
        """
        SELECT EXISTS (
            SELECT 1 FROM information_schema.tables
            WHERE table_schema = 'public' AND table_name = 'users'
        )
        """
    )
    if users_exists:
        await conn.execute(
            """
            UPDATE users
            SET license_suspended = 1
            WHERE registration_suspended = 1 AND license_suspended = 0
            """
        )
        await conn.execute(
            """
            UPDATE vehicles v
            SET status = 'suspended'
            FROM users u
            WHERE v.user_id = u.user_id
              AND u.registration_suspended = 1
              AND v.status = 'active'
            """
        )
        await conn.execute(
            """
            UPDATE trailers t
            SET status = 'suspended'
            FROM users u
            WHERE t.user_id = u.user_id
              AND u.registration_suspended = 1
              AND t.status = 'active'
            """
        )

    has_old_tickets = await conn.fetchval(
        """
        SELECT EXISTS (
            SELECT 1 FROM information_schema.tables
            WHERE table_name = 'tickets' AND table_schema = 'public'
        )
        """
    )
    has_support = await conn.fetchval(
        """
        SELECT EXISTS (
            SELECT 1 FROM information_schema.tables
            WHERE table_name = 'support_tickets' AND table_schema = 'public'
        )
        """
    )
    if has_old_tickets and has_support:
        await conn.execute(
            """
            INSERT INTO support_tickets (channel_id, user_id, category, status, created_at)
            SELECT channel_id, user_id, category, status, created_at FROM tickets
            ON CONFLICT (channel_id) DO NOTHING
            """
        )

    await conn.execute(
        """
        INSERT INTO bot_state (key, value) VALUES ('schema_version', $1)
        ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value
        """,
        str(_SCHEMA_VERSION),
    )
