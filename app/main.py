"""MyCents backend.

    uv run uvicorn app.main:app --reload --port 8080

Architecture, briefly: the Flutter app talks to this service and to the
extraction engine. The engine (a separate process on the GPU box) turns a
receipt photo into a draft; the user confirms it; this service categorizes
the confirmed items through the 6-stage pipeline and persists them.

Identity is Firebase; storage is Supabase Postgres. See docs/backend_plan.md.
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.v1.endpoints import health
from app.api.v1.router import api_router
from app.core.auth import init_firebase
from app.core.config import get_settings
from app.db import session
from app.services.categorization import classifier, reference

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-8s %(name)s: %(message)s",
)
logger = logging.getLogger("mycents")


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()

    if settings.auth_dev_bypass:
        # Loud on purpose: every request is treated as an authenticated dev
        # user while this is on.
        logger.warning("=" * 68)
        logger.warning("AUTH_DEV_BYPASS=1 — auth is DISABLED, all requests run as a dev user")
        logger.warning("Never set this outside local development.")
        logger.warning("=" * 68)

    init_firebase()
    await session.open_pool()

    # Fail fast and legibly rather than surfacing this later as a broken
    # stage-2 match on a real receipt.
    try:
        db = await session.ping()
        if not db["pg_trgm_resolves"]:
            logger.error(
                "pg_trgm does NOT resolve (search_path=%s). Stage-2 fuzzy "
                "matching will fail. See db/DATABASE.md §6.", db["search_path"],
            )
        else:
            logger.info("db ready (search_path=%s, pg_trgm ok)", db["search_path"])

        # Warm the stage 3-4 cache now rather than on the first receipt, so
        # the cost lands at boot instead of in a user-visible request.
        await reference.load()
        await classifier.load()
    except Exception as exc:  # noqa: BLE001
        logger.error("database not reachable at startup: %s", exc)

    try:
        yield
    finally:
        await session.close_pool()


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title="MyCents API",
        version="0.1.0",
        description=__doc__,
        lifespan=lifespan,
        # The interactive docs are a development affordance, not something to
        # expose alongside a service_role database connection.
        docs_url=None if settings.is_production else "/docs",
        redoc_url=None,
        openapi_url=None if settings.is_production else "/openapi.json",
    )

    # No credentials: auth is a bearer header the client sets explicitly,
    # which CORS treats as an ordinary header, and nothing uses cookies.
    # Combining "*" with allow_credentials=True makes Starlette echo any
    # Origin back with credentials allowed — an open door for no benefit.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.include_router(health.router)   # unauthenticated, unversioned
    app.include_router(api_router)      # /api/v1/*, Firebase-authenticated
    return app


app = create_app()
