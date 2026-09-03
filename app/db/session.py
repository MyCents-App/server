"""asyncpg connection pool.

One pool per process, opened in the app lifespan. Raw SQL by choice — see the
note in pyproject.toml.
"""

from __future__ import annotations

import logging
from typing import Any

import asyncpg

from app.core.config import get_settings

logger = logging.getLogger(__name__)

_pool: asyncpg.Pool | None = None


async def open_pool() -> asyncpg.Pool:
    """Create the pool. Called once from the lifespan handler."""
    global _pool
    if _pool is not None:
        return _pool

    settings = get_settings()
    _pool = await asyncpg.create_pool(
        dsn=settings.database_url,
        min_size=settings.db_pool_min,
        max_size=settings.db_pool_max,
        # THE gotcha (db/DATABASE.md §6). pg_trgm is installed in the
        # `extensions` schema on Supabase, so similarity() and % are
        # unqualified-invisible without this. Setting it as a server_setting
        # applies to every connection the pool hands out, including ones
        # created later to grow the pool — which is why it lives here and not
        # in a per-request "SET search_path".
        server_settings={"search_path": settings.db_search_path},
        # Supabase's pooler does not support prepared-statement caching in
        # transaction mode; disabling it is harmless in session mode and
        # avoids a class of "prepared statement already exists" errors if the
        # pooler mode is ever switched.
        statement_cache_size=0,
    )
    logger.info(
        "db pool open (min=%s max=%s search_path=%s)",
        settings.db_pool_min, settings.db_pool_max, settings.db_search_path,
    )
    return _pool


async def close_pool() -> None:
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None
        logger.info("db pool closed")


def get_pool() -> asyncpg.Pool:
    """The live pool. Raises if the lifespan handler has not run."""
    if _pool is None:
        raise RuntimeError("database pool is not open — is the app lifespan running?")
    return _pool


async def fetch_one(query: str, *args: Any) -> asyncpg.Record | None:
    async with get_pool().acquire() as conn:
        return await conn.fetchrow(query, *args)


async def fetch_all(query: str, *args: Any) -> list[asyncpg.Record]:
    async with get_pool().acquire() as conn:
        return await conn.fetch(query, *args)


async def fetch_value(query: str, *args: Any) -> Any:
    async with get_pool().acquire() as conn:
        return await conn.fetchval(query, *args)


async def ping() -> dict[str, Any]:
    """Readiness probe: prove the connection works AND that the search_path
    actually took effect, since a silently-wrong search_path is the failure
    mode that would otherwise surface much later as a broken stage-2 match."""
    async with get_pool().acquire() as conn:
        one = await conn.fetchval("select 1;")
        search_path = await conn.fetchval("show search_path;")
        # Resolves only if pg_trgm is reachable on the current search_path.
        trgm_ok = await conn.fetchval("select similarity('mycents', 'mycent') > 0;")
    return {"select_1": one, "search_path": search_path, "pg_trgm_resolves": bool(trgm_ok)}
