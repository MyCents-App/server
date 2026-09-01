#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Normalize the real scraped data in db-data/ into the reference-table shapes
defined by server/docs/db_plan.md §5, and emit one CSV per table.

Sources (ALL data comes from db-data/ — nothing is invented or pulled from
elsewhere in the project):

  db-data/MyCents Product Data/products.json    1,250 rows  makro-pro / bigc / watsons-th
  db-data/7-eleven/7eleven_products_full.json   3,934 rows  7-eleven-allonline
  db-data/MyCents Product Data/merchants.json      47 rows  curated services

Outputs (server/db/seed/):

  products.csv    normalized product rows           -> public.products
  brands.csv      derived: distinct brand -> dominant category  -> public.brands
  merchants.csv   1:1 from merchants.json           -> public.merchants
  shops.csv       derived: the retailers present in the data    -> public.shops

`keywords` gets no CSV — there is no keyword data in db-data/. The curated
keyword_db lives in test/mycents-data, which is not part of this repo.

Field mapping applied (db_plan.md §4 "Recommendation" / §5 target shape):

  name_th               -> name          (Thai name is what OCR reads)
  name_en               -> name_alt      (dropped when identical to name)
  product_id | product_code -> product_ref
  price_thb             -> price_thb     (numeric, may be null)
  (no field)            -> subcategory   (left null per §7 step 2)
  confidence            -> DROPPED       (§4: confidence is a pipeline concept)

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
    "Bills",
    "Health & Wellness",
    "Groceries",
    "Entertainment",
    "Education",
}

# Retailer source -> the shop name that appears on its receipts.
# Only sources actually present in db-data/ are listed.
SOURCE_TO_SHOP = {
    "makro-pro": "Makro",
    "bigc": "Big C",
    "watsons-th": "Watsons",
    "7-eleven-allonline": "7-Eleven",
}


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
    included — to single spaces. Two reasons this matters, both real:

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
    s = str(value).replace(" ", " ")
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
    """Read both product files and normalize into the §5 Product shape."""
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

            category = clean(rec.get("category"))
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
                    "subcategory": None,  # db_plan.md §7: null until backfilled
                    "price_thb": price,
                    "source": source,
                    "product_ref": product_ref,
                    "url": clean(rec.get("url")),
                }
            )

    return rows


def derive_brands(products: list[dict], stats: collections.Counter) -> list[dict]:
    """
    Aggregate distinct product brands into the §5 Brand shape.

    Grouped case-insensitively, because brands(lower(name)) is unique and the
    scrapes disagree on casing for the same brand (e.g. "BABYLOVE" from
    makro-pro vs "BabyLove" from 7-eleven-allonline). The display name kept is
    the most frequent original spelling.

    A brand's category is the one it appears under most often. Ties break on
    category name so the output is deterministic across runs. Provenance is
    the source that contributed the most rows for that brand.
    """
    by_category: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    by_source: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    by_spelling: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)

    for p in products:
        if not p["brand"]:
            continue
        key = p["brand"].casefold()
        by_category[key][p["category"]] += 1
        by_source[key][p["source"]] += 1
        by_spelling[key][p["brand"]] += 1

    rows = []
    for key, cats in sorted(by_category.items()):
        total = sum(cats.values())
        category, top = sorted(cats.items(), key=lambda kv: (-kv[1], kv[0]))[0]
        if len(cats) > 1:
            stats["brands_ambiguous_category"] += 1
            if top / total < 0.6:
                stats["brands_weak_majority"] += 1

        spellings = by_spelling[key]
        if len(spellings) > 1:
            stats["brands_case_variants_merged"] += len(spellings) - 1
        name, _ = sorted(spellings.items(), key=lambda kv: (-kv[1], kv[0]))[0]

        source, _ = sorted(by_source[key].items(), key=lambda kv: (-kv[1], kv[0]))[0]
        rows.append(
            {
                "name": name,
                "category": category,
                "subcategory": None,
                "aliases": pg_array(sorted(s for s in spellings if s != name)),
                "source": source,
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
        category = clean(rec.get("category"))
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


def derive_shops(products: list[dict], stats: collections.Counter) -> list[dict]:
    """
    Build the shops table from the retailers that actually appear in db-data/.

    default_category is the dominant category of that retailer's own catalog.
    That is honest to the data but not necessarily right for receipt matching —
    see the note printed at the end of the run.
    """
    by_source: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    for p in products:
        by_source[p["source"]][p["category"]] += 1

    rows = []
    for source, cats in sorted(by_source.items()):
        shop_name = SOURCE_TO_SHOP.get(source)
        if not shop_name:
            stats["skipped:unknown_source_for_shop"] += 1
            continue
        category, top = sorted(cats.items(), key=lambda kv: (-kv[1], kv[0]))[0]
        total = sum(cats.values())
        rows.append(
            {
                "name": shop_name,
                "name_th": None,  # not present in db-data/
                "aliases": pg_array([]),  # not present in db-data/
                "default_category": category,
                "source": "curated",
                "_share": f"{top}/{total}",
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
    brands = derive_brands(products, stats)
    merchants = load_merchants(args.repo_root, stats)
    shops = derive_shops(products, stats)

    print(f"\nwriting CSVs to {args.out_dir}")
    write_csv(
        args.out_dir / "products.csv",
        products,
        ["name", "name_alt", "brand", "category", "subcategory",
         "price_thb", "source", "product_ref", "url"],
    )
    write_csv(
        args.out_dir / "brands.csv",
        brands,
        ["name", "category", "subcategory", "aliases", "source"],
    )
    write_csv(
        args.out_dir / "merchants.csv",
        merchants,
        ["name_en", "name_th", "category", "type", "keywords", "source"],
    )
    write_csv(
        args.out_dir / "shops.csv",
        shops,
        ["name", "name_th", "aliases", "default_category", "source"],
    )

    print("\nstats")
    for key in sorted(stats):
        print(f"  {key:34} {stats[key]}")

    print("\ncategory distribution (products)")
    for cat, n in collections.Counter(p["category"] for p in products).most_common():
        print(f"  {cat:20} {n}")

    print("\nshops default_category, and how dominant it is in that retailer's catalog")
    for s in shops:
        print(f"  {s['name']:10} -> {s['default_category']:18} ({s['_share']} of its products)")
    print(
        "\n  NOTE: these are derived from catalog composition, not from receipt\n"
        "  behaviour. 7-Eleven lands on Shopping only because the scrape covered\n"
        "  the supermarket landing page (kitchenware/appliances/gift). A real\n"
        "  7-Eleven receipt is overwhelmingly Food & Dining — review this row\n"
        "  before the step-0 fast path relies on it.\n"
        "  shops.name_th and shops.aliases are empty because db-data/ has no\n"
        "  Thai shop names or aliases; step 0 needs them filled in to match\n"
        "  Thai receipt headers."
    )


if __name__ == "__main__":
    main()
