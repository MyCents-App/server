#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Map each retailer's own product taxonomy onto MyCents subcategories and emit
`subcategories.csv` for migration 0008 to load.

WHY THIS IS A SEPARATE SCRIPT
-----------------------------
`build_reference_seed.py` deliberately drops the taxonomy fields
(`makro_leaf_category`, `bigc_category`, `watsons_category`) — `db_plan.md`
§5 gives `products` no column for them. So the path is not in the database
and cannot be recovered with SQL alone: the mapping has to be rebuilt from
the source JSON and joined back on `(source, product_ref)`.

WHAT IS AND IS NOT MAPPED
-------------------------
    makro-pro     861   makro_leaf_category   e.g. "meat/pork/chilled"
    bigc          240   bigc_category         e.g. "snacks-and-desserts"
    watsons-th    149   watsons_category      e.g. "vitamins-minerals"
    7-eleven    3,934   NOTHING — see below
                -----
                1,250   24% of the catalogue

**7-Eleven is left NULL on purpose.** Its scrape carries a top-level category
and no finer signal. Deriving a subcategory from the product name would be
inventing reference data, and NULL already means "not known" to the pipeline.

VOCABULARY
----------
Values come from `models/category.dart`, so the analytics drill-down groups on
strings the app already knows. Two deliberate departures are recorded in
DEPARTURES below rather than bent to fit.

Usage:
    python3 build_subcategory_seed.py [--data-root PATH] [--out-dir PATH]
"""

from __future__ import annotations

import argparse
import collections
import csv
import json
import pathlib
import sys

# Makro leaf paths are matched by PREFIX, longest first, so a deeper path than
# the ones seen today still lands somewhere sensible.
MAKRO_PREFIXES: list[tuple[str, str]] = [
    ("dry-grocery/canned-packaged-food/canned-fish", "Meat & seafood"),
    ("dry-grocery/canned-packaged-food/coffee-creamers", "Drinks & beverages"),
    ("dry-grocery/eggs/", "Dairy & eggs"),
    ("dry-grocery/instant-meals/", "Instant & frozen"),
    ("dry-grocery/sauce-seasoning/", "Condiments & cooking"),
    ("dry-grocery/sweet-condiment/", "Condiments & cooking"),
    ("dry-grocery/cooking-oil-vinegar/", "Condiments & cooking"),
    ("dry-grocery/grains-rice-cereal/", "Condiments & cooking"),
    ("health-beauty/health-care/adult-food-supplement", "Supplements & vitamins"),
    ("health-beauty/health-care/first-aid-kits", "Pharmacy & medicine"),
    ("health-beauty/health-care/medical-surgical-masks", "Pharmacy & medicine"),
    ("alcoholic-beverages/", "Drinks & beverages"),
    ("beverages/", "Drinks & beverages"),
    ("fish-seafood/", "Meat & seafood"),
    ("meat/", "Meat & seafood"),
    ("fruit-vegetables/", "Fresh produce"),
    ("snacks-confectionery/", "Snacks & sweets"),
    ("household-supplies/", "Household supplies"),
    ("mom-baby/", "Personal care"),
    ("kitchen-dining/", "Home & furniture"),
    ("lifestyle/clothings/", "Clothing & shoes"),
    ("office-supplies/batteries/", "Electronics & gadgets"),
    ("pet-supplies/", "Pet supplies"),
]

BIGC = {
    "beverages": "Drinks & beverages",
    "eggs-milk-dairy-products": "Dairy & eggs",
    "household-essentials": "Household supplies",
    "pantry-and-ingredients": "Condiments & cooking",
    "prepared-meal": "Instant & frozen",
    "snacks-and-desserts": "Snacks & sweets",
    "pure-pharmacy": "Pharmacy & medicine",
}

WATSONS = {
    "serum": "Personal care",
    "vitamins-minerals": "Supplements & vitamins",
    "hygienic-mask": "Pharmacy & medicine",
}

DEPARTURES = """
  * 'Pet supplies' is not in models/category.dart. The 40 rows are cat and dog
    food; calling them 'Gifts' or 'Home & furniture' to fit the vocabulary
    would be less true than adding a word.
  * Makro groceries are categorised 'Food & Dining', whose subcategory list is
    about eating out (Restaurants, Fast food, Street food). A carton of UHT
    milk has no home there, so the DESCRIPTIVE subcategory is used —
    'Dairy & eggs', 'Meat & seafood' — even though those belong to the
    Groceries vocabulary. /analytics/by-subcategory groups on the stored
    string rather than validating against a list, so an accurate label beats
    an empty one. The real question this raises is whether those products are
    miscategorised at the TOP level; that is a separate decision.
"""


def ref(rec: dict) -> str:
    """The same key build_reference_seed.py used for products.product_ref."""
    v = rec.get("product_id") or rec.get("product_code")
    return str(v).strip() if v else ""


def makro_sub(leaf: str) -> str | None:
    for prefix, sub in sorted(MAKRO_PREFIXES, key=lambda p: -len(p[0])):
        if leaf == prefix.rstrip("/") or leaf.startswith(prefix):
            return sub
    return None


def main() -> None:
    here = pathlib.Path(__file__).resolve()
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--data-root", type=pathlib.Path,
                    default=here.parents[3] / "web_fetch")
    ap.add_argument("--out-dir", type=pathlib.Path, default=here.parent)
    args = ap.parse_args()

    products = args.data_root / "MyCents Product Data" / "products.json"
    if not products.exists():
        sys.exit(f"not found: {products}\nPass --data-root.")

    stats: collections.Counter = collections.Counter()
    rows: list[dict] = []

    for rec in json.loads(products.read_text(encoding="utf-8")):
        source, product_ref = rec.get("source"), ref(rec)
        if not product_ref:
            stats["skipped:no_product_ref"] += 1
            continue
        sub = None
        if source == "makro-pro" and rec.get("makro_leaf_category"):
            sub = makro_sub(rec["makro_leaf_category"])
            if sub is None:
                stats[f"unmapped:makro:{rec['makro_leaf_category']}"] += 1
        elif source == "bigc":
            sub = BIGC.get(rec.get("bigc_category") or "")
        elif source == "watsons-th":
            sub = WATSONS.get(rec.get("watsons_category") or "")
        if sub:
            rows.append({"source": source, "product_ref": product_ref, "subcategory": sub})
            stats[f"mapped:{source}"] += 1
        else:
            stats[f"unmapped:{source}"] += 1

    out = args.out_dir / "subcategories.csv"
    with out.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["source", "product_ref", "subcategory"])
        w.writeheader()
        w.writerows(rows)

    print(f"wrote {out}  ({len(rows)} rows)\n")
    for k, v in sorted(stats.items()):
        print(f"  {k:<46} {v}")
    print("\nsubcategories produced:")
    for k, v in collections.Counter(r["subcategory"] for r in rows).most_common():
        print(f"  {k:<26} {v}")
    print("\ndeliberate departures from models/category.dart:")
    print(DEPARTURES)


if __name__ == "__main__":
    main()
