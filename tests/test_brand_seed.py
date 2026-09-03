"""The brand seed CSV, checked for the properties step 0 depends on.

`brands.csv` is generated from `test/mycents-data/brand_db/brands.json` by
`db/seed/build_categorization_seed.py`. It is the file that actually reaches
Postgres, so it is the file worth asserting against.

Two things can silently break step 0 without breaking anything else:

  * a chain is filed under a subcategory outside
    `SINGLE_CATEGORY_SUBCATEGORIES`, so it resolves to nothing (this is what
    every wikidata-sourced eatery did — 'Retail' is not an allowlisted
    subcategory, so Bar-B-Q Plaza contributed exactly as much as an unknown
    merchant);
  * a mixed-basket merchant drifts INTO the allowlist, which mislabels every
    item on those receipts.
"""

from __future__ import annotations

import csv
import pathlib
import re

import pytest

from app.services.categorization.matcher import normalize
from app.services.categorization.shop_context import SINGLE_CATEGORY_SUBCATEGORIES

BRANDS_CSV = pathlib.Path(__file__).resolve().parents[1] / "db" / "seed" / "brands.csv"


def _pg_array(value: str) -> list[str]:
    """Parse the Postgres array literal the seed builder emits."""
    if not value or value == "{}":
        return []
    return [
        m.replace('\\"', '"').replace("\\\\", "\\")
        for m in re.findall(r'"((?:[^"\\]|\\.)*)"', value)
    ]


@pytest.fixture(scope="module")
def rows() -> list[dict]:
    if not BRANDS_CSV.exists():  # pragma: no cover - generated file
        pytest.skip(f"{BRANDS_CSV} not generated; run build_categorization_seed.py")
    with BRANDS_CSV.open(encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


@pytest.fixture(scope="module")
def by_name(rows) -> dict[str, dict]:
    return {r["name"].lower(): r for r in rows}


# Thai chains whose receipts should carry a category for every line. Kept as
# an explicit list rather than "everything Food & Dining" so that adding a
# chain under the wrong subcategory is a test failure, not a silent no-op.
STEP0_CHAINS = [
    # bubble tea / cafes
    "mixue", "kamu kamu", "koi the", "bearhouse", "fire tiger",
    "punthai coffee", "class cafe", "dakasi",
    # suki / hotpot / sit-down
    "suki teenoi", "mo-mo-paradise", "sukishi", "shabu indy",
    "hachiban ramen", "ootoya", "katsuya", "zen restaurant", "sizzler",
    "santa fe steak", "coca suki", "laem charoen seafood",
    # fast food
    "texas chicken", "popeyes", "dairy queen", "auntie anne's", "a&w",
    # bakery
    "swensen's", "dunkin'", "krispy kreme", "baskin-robbins", "puff & pie",
    "daddy dough",
    # wikidata rows whose generic subcategory was corrected — these were
    # present all along and resolved to nothing
    "chester's", "the pizza company", "bar-b-q plaza", "din tai fung",
    "black canyon", "chatramue", "cha tra mue", "mikucha", "ochaya",
    "tiger sugar", "d'oro",
]

# Mixed baskets. `brands` files several of these under Food & Dining, which
# is right for matching the name inside an ITEM and wrong as a receipt-wide
# default — see shop_context's module docstring.
MIXED_BASKETS = [
    "7-eleven", "big c", "lotus's", "makro", "tops", "familymart",
    "watsons", "boots", "tops market", "tops food hall", "tops daily",
    "108 shop", "jiffy",
]


@pytest.mark.parametrize("name", STEP0_CHAINS)
def test_chain_can_drive_step_zero(by_name, name):
    row = by_name.get(name)
    assert row is not None, f"{name!r} missing from brands.csv"
    assert row["subcategory"] in SINGLE_CATEGORY_SUBCATEGORIES, (
        f"{name!r} has subcategory {row['subcategory']!r}, which is not in the "
        "step-0 allowlist — it will contribute nothing"
    )


@pytest.mark.parametrize("name", MIXED_BASKETS)
def test_mixed_basket_never_drives_step_zero(by_name, name):
    row = by_name.get(name)
    if row is None:
        pytest.skip(f"{name!r} not in the seed")
    assert row["subcategory"] not in SINGLE_CATEGORY_SUBCATEGORIES, (
        f"{name!r} is a mixed basket but its subcategory "
        f"{row['subcategory']!r} is allowlisted — every item on those "
        "receipts would take a shop-level default"
    )


# Tokens claimed by more than one brand. `reference.py` resolves these with
# "longest brand name wins", so a collision is only a bug when the loser was
# the better answer. Each entry below has been checked; the value records the
# brand that wins and why that is acceptable.
KNOWN_TOKEN_COLLISIONS = {
    # Both are mixed baskets ('Supermarket' / 'Retail'), so whichever wins,
    # step 0 declines. Only stage-3 item matching sees a difference, and no
    # item is called "tops market".
    "tops market": "tops market",
    # The wikidata row files Fuji as generic Retail; the curated row knows it
    # is a restaurant. The longer name wins, which is the row we want.
    "fuji": "Fuji Restaurant",
    # Two spellings of the same tea chain, both corrected to Coffee & cafe,
    # so the winner is immaterial.
    "chatramue": "cha tra mue",
}


def test_match_token_collisions_are_known(rows):
    """A token shared by two brands is silently resolved by 'longest name
    wins' in reference.py, so one of the two stops being reachable. That is
    tolerable only for the cases audited in KNOWN_TOKEN_COLLISIONS."""
    owners: dict[str, list[str]] = {}
    for row in rows:
        for token in [row["name"], *_pg_array(row["aliases"])]:
            norm = normalize(token)
            if norm:
                owners.setdefault(norm, []).append(row["name"])

    unexpected = []
    for token, names in owners.items():
        if len(set(names)) < 2:
            continue
        winner = max(names, key=len)
        if KNOWN_TOKEN_COLLISIONS.get(token) != winner:
            unexpected.append(f"{token!r}: {sorted(set(names))} -> {winner!r}")
    assert not unexpected, (
        "unaudited brand-token collisions:\n  " + "\n  ".join(unexpected)
    )
