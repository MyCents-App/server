"""Liveness and readiness. Both unauthenticated by design — a health check
that needs a Firebase token cannot be used by a container orchestrator."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status

from app.core.config import Settings, get_settings
from app.db import session

router = APIRouter(tags=["health"])


@router.get("/health")
async def health() -> dict:
    """Liveness: the process is up. No I/O, never fails while serving."""
    return {"ok": True}


@router.get("/health/ready")
async def ready(settings: Settings = Depends(get_settings)) -> dict:
    """Readiness: the database answers AND pg_trgm resolves.

    The pg_trgm check is not padding. On Supabase the extension lives in the
    `extensions` schema, so a connection with the default search_path
    connects fine, serves most queries fine, and fails only at stage-2 fuzzy
    matching. Surfacing it here turns a confusing mid-pipeline error into a
    boot-time signal (db/DATABASE.md §6).
    """
    try:
        db = await session.ping()
    except Exception as exc:  # noqa: BLE001 -- report, don't crash the probe
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"database unreachable: {type(exc).__name__}: {exc}",
        )

    if not db["pg_trgm_resolves"]:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "pg_trgm does not resolve on this connection "
                f"(search_path={db['search_path']!r}). Stage-2 fuzzy matching "
                "would fail. Set DB_SEARCH_PATH=public,extensions in server/.env."
            ),
        )

    return {
        "ok": True,
        "environment": settings.environment,
        "auth_dev_bypass": settings.auth_dev_bypass,
        "database": db,
    }
