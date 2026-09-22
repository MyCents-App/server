"""v1 API surface. Endpoints are added here as they land, following the build
order in docs/backend_plan.md §8."""

from __future__ import annotations

from fastapi import APIRouter

from app.api.v1.endpoints import (
    analytics, categories, engine, expenses, me, receipts, splits,
)

api_router = APIRouter(prefix="/api/v1")
api_router.include_router(me.router)
api_router.include_router(receipts.router)
api_router.include_router(categories.router)
# expenses.py owns GET /receipts (the history list); receipts.py owns
# /receipts/categorize and /receipts/{id}. Registered after, so its literal
# paths do not shadow the parameterised ones.
api_router.include_router(expenses.router)
api_router.include_router(analytics.router)
api_router.include_router(splits.router)
# The extraction engine, behind Firebase auth so its API key stays here.
api_router.include_router(engine.router)

# Still to come:
#   RAG insight endpoint (needs an LLM key; see .env.example)
#   FCM push on notification insert (docs/backend_plan.md §6)
