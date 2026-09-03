#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Normalize the real scraped data in db-data/ into the reference-table shapes
defined by server/docs/db_plan.md §5, and emit one CSV per table.

This implements db_plan.md §7 step 1 literally. §7 names exactly three source
files, and only these are read:

  db-data/MyCents Product Data/products.json     1,250 rows  makro-pro / bigc / watsons-th
  db-data/7-eleven/7eleven_products_full.json    3,934 rows  7-eleven-allonline
  db-data/MyCents Product Data/merchants.json       47 rows  curated services

Outputs (server/db/seed/):

  products.csv    5,184 normalized product rows  -> public.products
  merchants.csv      47 rows, 1:1                -> public.merchants

Deliberately NOT produced, to stay within the plan:

  * brands.csv  — §4 names test/mycents-data/brand_db/brands.json as the seed
    source for `brands`. That folder is not in this repo, and deriving rows
    from products.brand is an extension §7 never asks for. `brands` stays empty.
  * keywords    — same: the curated keyword_db is not in this repo.
  * shops       — thesis §3.5 describes a shops table but §5 does not define
    one, so it does not exist.
  * the *_products_sample.json files elsewhere in db-data/ — older scrapes
    whose categories came from the superseded keyword-guessing categorize()
    rather than each retailer's own taxonomy. §7 does not name them.

Field mapping (db_plan.md §4 "Recommendation" -> §5 target shape):

  name_th                   -> name          (Thai name is what OCR reads)
  name_en                   -> name_alt      (dropped when identical to name)
  product_id | product_code -> product_ref
  price_thb                 -> price_thb     (numeric, may be null)
  (no field)                -> subcategory   (left null per §7 step 2)
  confidence                -> DROPPED       (§4: a pipeline concept, not
                                              a property of reference data)

Usage:
    python3 build_reference_seed.py [--repo-root PATH] [--out-dir PATH]
"""

from __future__ import annotations

import argparse
import collections
import csv
import json
import pathlib
import sys

# The 8 fixed top-level categories (must match the expense_category enum).
VALID_CATEGORIES = {
    "Food & Dining",
    "Transport",
    "Shopping",
    "Bills & Utilities",
    "Health & Wellness",
    "Groceries",
    "Entertainment",
    "Education",
}

# Upstream sources predate migration 0002 and still spell this category
# "Bills" (web_fetch/MyCents Product Data/merchants.json labels 15 rows that
# way). The enum — and every other layer: the Flutter app, the spec, the
# working categorizer, the brand/keyword seed data — says "Bills & Utilities".
# Normalizing on import keeps the raw scrape files untouched as the audit
# trail while the CSVs stay loadable against the current schema.
#
# Without this, a rebuild from scratch (0001 -> 0002 -> seed) fails on the
# enum cast for those 15 merchant rows.
CATEGORY_ALIASES = {
    "Bills": "Bills & Utilities",
}


def normalize_category(value: str | None) -> str | None:
    """Map a source category label onto the expense_category enum spelling."""
    if value is None:
        return None
    return CATEGORY_ALIASES.get(value, value)


def pg_array(values) -> str:
    """Render a Python list as a Postgres array literal for CSV import."""
    if not values:
        return "{}"
    parts = []
    for v in values:
        s = str(v).replace("\\", "\\\\").replace('"', '\\"')
        parts.append(f'"{s}"')
    return "{" + ",".join(parts) + "}"


def clean(value) -> str | None:
    """
    Normalize a string field; empty/whitespace-only becomes None.

    Collapses ALL whitespace — newlines, tabs and non-breaking spaces
    included — to single spaces. Two reasons, both real:

      * 5 names in the 7-Eleven scrape contain literal newlines (the site
        wraps long titles). A newline inside a CSV field is legal but many
        importers, including dashboard uploaders, mishandle it.
      * Several names contain U+00A0 (non-breaking space). OCR emits an
        ordinary space, so a raw \xa0 silently defeats the stage-1 exact
        match — the lookup would never fire for those products.

    A newline or nbsp inside a product name is a scrape artifact, never
    meaningful, so normalizing is lossless for matching purposes.
    """
    if value is None:
        return None
    s = str(value).replace("\xa0", " ")
    s = " ".join(s.split())          # collapses \n, \r, \t and runs of spaces
    return s or None


def to_number(value):
    """Coerce a price to float, or None. Rejects negatives and zero."""
    if value is None or value == "":
        return None
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    return n if n > 0 else None


def load_products(repo_root: pathlib.Path, stats: collections.Counter) -> list[dict]:
    """Read the two product files named by §7 and normalize into §5's shape."""
    files = [
        repo_root / "db-data" / "MyCents Product Data" / "products.json",
        repo_root / "db-data" / "7-eleven" / "7eleven_products_full.json",
    ]

    rows: list[dict] = []
    seen_refs: set[tuple[str, str]] = set()

    for path in files:
        if not path.exists():
            sys.exit(f"missing source file: {path}")
        raw = json.loads(path.read_text(encoding="utf-8"))
        stats[f"read:{path.name}"] = len(raw)

        for rec in raw:
            source = clean(rec.get("source"))
            if not source:
                stats["skipped:no_source"] += 1
                continue

            category = normalize_category(clean(rec.get("category")))
            if category not in VALID_CATEGORIES:
                stats["skipped:bad_category"] += 1
                continue

            name_th = clean(rec.get("name_th"))
            name_en = clean(rec.get("name_en"))

            # Thai name preferred. The 149 watsons-th rows carry only an
            # English name (the Watsons dumps are English-only), so fall
            # back rather than dropping real products.
            name = name_th or name_en
            if not name:
                stats["skipped:no_name"] += 1
                continue
            if not name_th:
                stats["name_from_english_fallback"] += 1

            name_alt = name_en if name_en and name_en != name else None

            # watsons-th uses product_code; the others use product_id.
            product_ref = clean(rec.get("product_id")) or clean(rec.get("product_code"))

            # The unique index products(source, product_ref) would reject a
            # repeat, so drop it here and report it instead of failing the load.
            if product_ref:
                key = (source, product_ref)
                if key in seen_refs:
                    stats["skipped:duplicate_ref"] += 1
                    continue
                seen_refs.add(key)
            else:
                stats["no_product_ref"] += 1

            price = to_number(rec.get("price_thb"))
            if price is None:
                stats["no_price"] += 1

            brand = clean(rec.get("brand"))
            if not brand:
                stats["no_brand"] += 1

            rows.append(
                {
                    "name": name,
                    "name_alt": name_alt,
                    "brand": brand,
                    "category": category,
                    "subcategory": None,  # db_plan.md §7 step 2: null until backfilled
                    "price_thb": price,
                    "source": source,
                    "product_ref": product_ref,
                    "url": clean(rec.get("url")),
                }
            )

    return rows


def load_merchants(repo_root: pathlib.Path, stats: collections.Counter) -> list[dict]:
    """Read merchants.json 1:1 into the §5 Merchant shape."""
    path = repo_root / "db-data" / "MyCents Product Data" / "merchants.json"
    if not path.exists():
        sys.exit(f"missing source file: {path}")
    raw = json.loads(path.read_text(encoding="utf-8"))
    stats[f"read:{path.name}"] = len(raw)

    rows = []
    seen: set[str] = set()
    for rec in raw:
        name_en = clean(rec.get("name_en"))
        category = normalize_category(clean(rec.get("category")))
        if not name_en or category not in VALID_CATEGORIES:
            stats["skipped:merchant_invalid"] += 1
            continue
        if name_en.lower() in seen:
            stats["skipped:merchant_duplicate"] += 1
            continue
        seen.add(name_en.lower())
        rows.append(
            {
                "name_en": name_en,
                "name_th": clean(rec.get("name_th")),
                "category": category,
                "type": clean(rec.get("type")),
                "keywords": pg_array(rec.get("keywords") or []),
                "source": "curated",
            }
        )
    return rows


def write_csv(path: pathlib.Path, rows: list[dict], columns: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(
            fh, fieldnames=columns, extrasaction="ignore", lineterminator="\n"
        )
        writer.writeheader()
        for row in rows:
            writer.writerow({c: ("" if row.get(c) is None else row.get(c)) for c in columns})
    print(f"  wrote {path.name:16} {len(rows):>6} rows")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--repo-root",
        default=pathlib.Path(__file__).resolve().parents[3],
        type=pathlib.Path,
        help="repo root containing db-data/ (default: three levels up from this file)",
    )
    parser.add_argument(
        "--out-dir",
        default=pathlib.Path(__file__).resolve().parent,
        type=pathlib.Path,
        help="where to write the CSVs (default: alongside this script)",
    )
    args = parser.parse_args()

    stats: collections.Counter = collections.Counter()

    products = load_products(args.repo_root, stats)
    merchants = load_merchants(args.repo_root, stats)

    print(f"\nwriting CSVs to {args.out_dir}")
    write_csv(
        args.out_dir / "products.csv",
        products,
        ["name", "name_alt", "brand", "category", "subcategory",
         "price_thb", "source", "product_ref", "url"],
    )
    write_csv(
        args.out_dir / "merchants.csv",
        merchants,
        ["name_en", "name_th", "category", "type", "keywords", "source"],
    )

    print("\nstats")
    for key in sorted(stats):
        print(f"  {key:34} {stats[key]}")

    print("\ncategory distribution (products)")
    for cat, n in collections.Counter(p["category"] for p in products).most_common():
        print(f"  {cat:20} {n}")

    print(
        "\nnot produced, per db_plan.md:\n"
        "  brands   — §4 seed source is test/mycents-data/brand_db, not in this repo\n"
        "  keywords — §4 seed source is test/mycents-data/keyword_db, not in this repo\n"
        "  shops    — §5 defines no such table (thesis §3.5 does; the plan does not)"
    )


if __name__ == "__main__":
    main()
