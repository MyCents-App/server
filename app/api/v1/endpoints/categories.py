"""The fixed category list, served so the client never hardcodes it."""

from __future__ import annotations

from fastapi import APIRouter

from app.services.categorization import reference
from app.services.categorization.pipeline import CATEGORIES

router = APIRouter(tags=["reference"])


@router.get("/categories")
async def list_categories() -> dict:
    """The 8 top-level categories, in display order.

    Subcategories are deliberately NOT served: they live in the Flutter app
    (models/category.dart) and are still changing, which is exactly why
    expense_items.subcategory is free text rather than an enum
    (db/HANDOVER.md §4). Serving them from here would create a second source
    of truth.
    """
    return {"categories": CATEGORIES}


@router.get("/categorization/stats")
async def categorization_stats() -> dict:
    """What the stage 3-4 matcher currently holds in memory. Useful for
    confirming a seed load took effect without opening a SQL console."""
    return reference.get().stats()
