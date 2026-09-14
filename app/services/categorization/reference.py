"""In-memory reference cache for pipeline stages 3-4.

Loaded once at startup from Postgres, refreshed when the step-6 learning loop
writes a new row. Small by design: 158 brands (419 tokens with aliases),
2,265 keywords, 47 merchants.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from app.db import session
from app.services.categorization.matcher import normalize

logger = logging.getLogger(__name__)

# A keyword below this weight is never allowed to decide a category on its
# own. Carried from test/backend/categorizer.py::KEYWORD_MIN_CONFIDENCE, and
# it matches the data: 2,262 of 2,265 seeded keywords sit at or above it.
KEYWORD_MIN_CONFIDENCE = 0.70


@dataclass(frozen=True)
class BrandEntry:
    name: str
    category: str
    subcategory: str | None


@dataclass(frozen=True)
class KeywordEntry:
    keyword: str
    category: str
    weight: float
    # Null for every google-taxonomy row and for curated keywords too generic
    # to place (`food`, `ข้าว`) — see db/seed/keyword_subcategories.json.
    subcategory: str | None = None


@dataclass
class ReferenceCache:
    # token -> brand. One entry per brand name AND per alias, so the receipt
    # abbreviations ("MCD", "แมค") are first-class match targets.
    brand_tokens: dict[str, BrandEntry] = field(default_factory=dict)
    keywords: list[KeywordEntry] = field(default_factory=list)
    loaded: bool = False

    def stats(self) -> dict[str, int]:
        return {
            "brand_tokens": len(self.brand_tokens),
            "keywords": len(self.keywords),
            "keywords_live": sum(
                1 for k in self.keywords if k.weight >= KEYWORD_MIN_CONFIDENCE
            ),
        }


_cache = ReferenceCache()


# `merchants.type` is a descriptive slug of the service a merchant provides,
# not a MyCents subcategory: `electricity`, `ride-hailing`, `streaming-video`.
# Passing it through as a subcategory put values outside the app's vocabulary
# into expense_items, and /analytics/by-subcategory groups on the stored
# string — so `electricity` and `Electricity` became two slices of one thing.
#
# Unmapped types resolve to None rather than to a guess: a merchant match is
# still worth having for its CATEGORY even when the service has no second
# level in the app's lists (a loan, a condo fee).
_MERCHANT_TYPE_SUBCATEGORY = {
    "electricity": "Electricity",
    "water": "Water",
    "internet": "Internet & phone",
    "internet-phone": "Internet & phone",
    "mobile-internet": "Internet & phone",
    "insurance": "Insurance",
    "housing": "Rent & housing",
    "public-transit": "Public transit",
    "rail": "Public transit",
    "bus": "Public transit",
    "transit-card": "Public transit",
    "ride-hailing": "Ride-hailing",
    "taxi": "Ride-hailing",
    "fuel": "Fuel & parking",
    "toll": "Tolls & expressway",
    "cinema": "Movies & cinema",
    "streaming-video": "Streaming services",
    "streaming-music": "Streaming services",
    "games": "Games & gaming",
    "app-store": "Subscriptions",
    # Deliberately unmapped: `airline` (no travel subcategory exists) and
    # `loan` (Bills & Utilities has no lending entry).
}


async def load() -> ReferenceCache:
    """(Re)load the cache from Postgres."""
    brand_tokens: dict[str, BrandEntry] = {}

    for row in await session.fetch_all(
        "select name, category, subcategory, aliases from brands;"
    ):
        entry = BrandEntry(
            name=row["name"],
            category=row["category"],
            subcategory=row["subcategory"],
        )
        for token in [row["name"], *(row["aliases"] or [])]:
            norm = normalize(token or "")
            if norm:
                # Longest token wins a collision: a more specific brand
                # string is the better attribution.
                existing = brand_tokens.get(norm)
                if existing is None or len(entry.name) > len(existing.name):
                    brand_tokens[norm] = entry

    # Merchants feed the same stage. They are the service-category reference
    # (Grab, BTS, AIS, Netflix) — Transport/Bills/Entertainment have no
    # retail SKU, so they can never be reached by stages 1-2 (db_plan.md §4).
    for row in await session.fetch_all(
        "select name_en, name_th, category, type, keywords from merchants;"
    ):
        entry = BrandEntry(
            name=row["name_en"],
            category=row["category"],
            subcategory=_MERCHANT_TYPE_SUBCATEGORY.get(row["type"]),
        )
        for token in [row["name_en"], row["name_th"], *(row["keywords"] or [])]:
            norm = normalize(token or "")
            # Do not let a merchant keyword shadow a real brand token.
            if norm and norm not in brand_tokens:
                brand_tokens[norm] = entry

    keywords = [
        KeywordEntry(
            keyword=normalize(row["keyword"]),
            category=row["category"],
            weight=float(row["confidence_weight"] or 0.0),
            subcategory=row["subcategory"],
        )
        for row in await session.fetch_all(
            "select keyword, category, confidence_weight, subcategory from keywords;"
        )
    ]
    # Highest weight first, then longest: the first hit while scanning is
    # then the strongest and most specific one, so stage 4 can stop early.
    keywords.sort(key=lambda k: (-k.weight, -len(k.keyword)))

    global _cache
    _cache = ReferenceCache(brand_tokens=brand_tokens, keywords=keywords, loaded=True)
    logger.info("reference cache loaded: %s", _cache.stats())
    return _cache


def get() -> ReferenceCache:
    return _cache


async def ensure_loaded() -> ReferenceCache:
    if not _cache.loaded:
        return await load()
    return _cache
