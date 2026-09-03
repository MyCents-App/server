#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Normalize the curated brand + keyword data into the `brands` and `keywords`
table shapes (db_plan.md §5) and emit one CSV per table.

This is the companion to build_reference_seed.py, which covers products +
merchants (pipeline stages 1-2). This one covers stages 3-4, which have been
inert since the database was built: db/HANDOVER.md §6 and db/README.md both
record `brands` and `keywords` as "empty by design", because their seed
sources live in test/mycents-data and that folder is not part of the server
repo. It is present in the wider capstone working tree, so this script reads
it from there via --data-root.

Sources (both required):

  test/mycents-data/brand_db/brands.json       158 rows   manual + wikidata
  test/mycents-data/keyword_db/keywords.json  2265 rows   manual + google_taxonomy

Outputs (server/db/seed/):

  brands.csv     -> public.brands
  keywords.csv   -> public.keywords

Field mapping
-------------
brands.json                        -> brands
  brand_name                       -> name
  category                         -> category      (enum; normalized, see below)
  subcategory                      -> subcategory
  aliases[]                        -> aliases       (Postgres text[] literal)
  source                           -> source        (enum; mapped, see below)
  added_date                       -> DROPPED       (created_at defaults to now())

keywords.json                      -> keywords
  keyword                          -> keyword
  category                         -> category
  confidence_weight                -> confidence_weight
  source                           -> source
  (derived from script)            -> language      'th' | 'en'
  subcategory                      -> DROPPED       (no such column; §5 does
                                                     not give keywords one —
                                                     only 26 of 2265 rows
                                                     carry a value at all)
  added_date                       -> DROPPED

Prerequisites: migrations 0002 (category rename) and 0003 (source values).

Usage:
    python3 build_categorization_seed.py [--data-root PATH] [--out-dir PATH]
"""

from __future__ import annotations

import argparse
import collections
import csv
import json
import pathlib
import sys

# The 8 fixed top-level categories (must match the expense_category enum as
# it stands after migration 0002).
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

# Kept in step with build_reference_seed.py. Harmless here (this data already
# uses the post-0002 spelling) but present so the two importers cannot drift.
CATEGORY_ALIASES = {
    "Bills": "Bills & Utilities",
}

# JSON `source` value -> data_source enum value. 'wikidata' and
# 'google-taxonomy' are added by migration 0003; the hyphen matches the
# enum's existing style ('makro-pro', '7-eleven-allonline').
SOURCE_MAP = {
    "manual": "manual",
    "wikidata": "wikidata",
    "google_taxonomy": "google-taxonomy",
    "google-taxonomy": "google-taxonomy",
    "curated": "curated",
    "user_review": "user_added",
}

# The categorizer only consults a keyword whose weight clears this bar
# (test/backend/categorizer.py KEYWORD_MIN_CONFIDENCE). Rows below it are
# still loaded — they are valid reference data and the threshold is a
# pipeline tuning knob, not a data property — but they are counted so the
# summary is honest about how much of the table is actually live.
KEYWORD_MIN_CONFIDENCE = 0.70


def normalize_category(value: str | None) -> str | None:
    if value is None:
        return None
    return CATEGORY_ALIASES.get(value, value)


def clean(value) -> str | None:
    """
    Normalize a string field; empty/whitespace-only becomes None.

    Same discipline as build_reference_seed.py's clean(), and for the same
    reason: OCR emits ordinary spaces, so a stray U+00A0 or newline in a
    brand name or keyword would silently never match. Matching happens
    against these exact strings, so this is correctness, not cosmetics.
    """
    if value is None:
        return None
    s = str(value).replace("\xa0", " ")
    s = " ".join(s.split())
    return s or None


def is_thai(s: str) -> bool:
    """True if the string contains any Thai codepoint (U+0E00-U+0E7F)."""
    return any("฀" <= ch <= "๿" for ch in s)


def pg_array(values) -> str:
    """Render a Python list as a Postgres array literal for CSV import."""
    if not values:
        return "{}"
    parts = []
    for v in values:
        s = str(v).replace("\\", "\\\\").replace('"', '\\"')
        parts.append(f'"{s}"')
    return "{" + ",".join(parts) + "}"


def load_brands(path: pathlib.Path, stats: collections.Counter) -> list[dict]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    stats[f"read:{path.name}"] = len(raw)

    rows: list[dict] = []
    seen: set[str] = set()

    for rec in raw:
        name = clean(rec.get("brand_name"))
        if not name:
            stats["skipped:brand_no_name"] += 1
            continue

        category = normalize_category(clean(rec.get("category")))
        if category not in VALID_CATEGORIES:
            stats["skipped:brand_bad_category"] += 1
            continue

        source = SOURCE_MAP.get(clean(rec.get("source")) or "manual")
        if source is None:
            stats["skipped:brand_bad_source"] += 1
            continue

        # brands_name_lower_uniq would reject a repeat; drop it here and
        # report rather than failing the whole load.
        key = name.lower()
        if key in seen:
            stats["skipped:brand_duplicate"] += 1
            continue
        seen.add(key)

        # Aliases carry the receipt abbreviations the matcher actually needs
        # ("MCD", "แมค"). Clean each, drop empties, dedupe case-insensitively
        # while preserving the original casing and order.
        aliases: list[str] = []
        alias_seen: set[str] = set()
        for a in rec.get("aliases") or []:
            a_clean = clean(a)
            if not a_clean:
                continue
            if a_clean.lower() in alias_seen:
                stats["dropped:duplicate_alias"] += 1
                continue
            alias_seen.add(a_clean.lower())
            aliases.append(a_clean)

        if not aliases:
            stats["brand_without_aliases"] += 1
        stats["aliases_total"] += len(aliases)
        if is_thai(name) or any(is_thai(a) for a in aliases):
            stats["brand_with_thai_form"] += 1

        rows.append(
            {
                "name": name,
                "category": category,
                "subcategory": clean(rec.get("subcategory")),
                "aliases": pg_array(aliases),
                "source": source,
            }
        )

    return rows


def load_keywords(path: pathlib.Path, stats: collections.Counter) -> list[dict]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    stats[f"read:{path.name}"] = len(raw)

    rows: list[dict] = []
    seen: set[tuple[str, str]] = set()

    for rec in raw:
        keyword = clean(rec.get("keyword"))
        if not keyword:
            stats["skipped:keyword_no_text"] += 1
            continue

        category = normalize_category(clean(rec.get("category")))
        if category not in VALID_CATEGORIES:
            stats["skipped:keyword_bad_category"] += 1
            continue

        source = SOURCE_MAP.get(clean(rec.get("source")) or "manual")
        if source is None:
            stats["skipped:keyword_bad_source"] += 1
            continue

        weight = rec.get("confidence_weight")
        try:
            weight = float(weight)
        except (TypeError, ValueError):
            stats["skipped:keyword_bad_weight"] += 1
            continue
        # The column is numeric(4,3) with a 0..1 check constraint.
        if not (0.0 <= weight <= 1.0):
            stats["skipped:keyword_weight_out_of_range"] += 1
            continue
        if weight < KEYWORD_MIN_CONFIDENCE:
            stats["loaded_but_below_pipeline_threshold"] += 1

        # keywords_keyword_category_uniq is on (lower(keyword), category).
        key = (keyword.lower(), category)
        if key in seen:
            stats["skipped:keyword_duplicate"] += 1
            continue
        seen.add(key)

        if rec.get("subcategory"):
            stats["dropped:keyword_subcategory"] += 1

        language = "th" if is_thai(keyword) else "en"
        stats[f"language:{language}"] += 1

        rows.append(
            {
                "keyword": keyword,
                "category": category,
                "confidence_weight": f"{weight:.3f}",
                "source": source,
                "language": language,
            }
        )

    _apply_gap_fill(path.parent, rows, seen, stats)
    return rows


def _apply_gap_fill(
    _source_dir: pathlib.Path,
    rows: list[dict],
    seen: set[tuple[str, str]],
    stats: collections.Counter,
) -> None:
    """Merge db/seed/keywords_gap_fill.json into the keyword rows.

    Half the keywords specified by MyCents_Data_Collection_Guide.md §1.3 (69
    of 137) were never entered into keyword_db/keywords.json. Since stage 4 is
    the pipeline's biggest contributor by a wide margin — it resolves ~36% of
    real gold items on its own, against 2.5% for the scraped product catalog —
    that gap is the single largest lever on how much manual review the product
    asks of its users.

    The file also carries corrections for rows that are present but misfiled.
    Both are applied here so the CSV stays the one build artifact.
    """
    gap_path = pathlib.Path(__file__).resolve().parent / "keywords_gap_fill.json"
    if not gap_path.exists():
        stats["gap_fill:file_absent"] += 1
        return

    doc = json.loads(gap_path.read_text(encoding="utf-8"))

    # Corrections first: re-point a misfiled row before dedup sees it.
    fixes = {
        (c["keyword"].lower(), c["from_category"]): c["to_category"]
        for c in doc.get("corrections", [])
    }
    if fixes:
        for row in rows:
            target = fixes.get((row["keyword"].lower(), row["category"]))
            if target:
                seen.discard((row["keyword"].lower(), row["category"]))
                row["category"] = target
                seen.add((row["keyword"].lower(), target))
                stats["gap_fill:corrected"] += 1

    for rec in doc.get("keywords", []):
        keyword = clean(rec.get("keyword"))
        category = normalize_category(clean(rec.get("category")))
        if not keyword or category not in VALID_CATEGORIES:
            stats["gap_fill:skipped_invalid"] += 1
            continue
        key = (keyword.lower(), category)
        if key in seen:
            stats["gap_fill:already_present"] += 1
            continue
        weight = float(rec.get("confidence_weight", 0.0))
        if not (0.0 <= weight <= 1.0):
            stats["gap_fill:skipped_bad_weight"] += 1
            continue
        seen.add(key)
        rows.append(
            {
                "keyword": keyword,
                "category": category,
                "confidence_weight": f"{weight:.3f}",
                # 'manual' is honest: these are hand-curated from the project's
                # own written spec, same provenance as the existing curated set.
                "source": "manual",
                "language": "th" if is_thai(keyword) else "en",
            }
        )
        stats["gap_fill:added"] += 1


def write_csv(path: pathlib.Path, fieldnames: list[str], rows: list[dict]) -> None:
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: ("" if row.get(k) is None else row[k]) for k in fieldnames})
    print(f"  wrote {path.name:<16} {len(rows):>5} rows")


def main() -> None:
    here = pathlib.Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--data-root",
        # here = <capstone>/server/db/seed, so parents[2] is <capstone>.
        default=here.parents[2] / "test" / "mycents-data",
        type=pathlib.Path,
        help="the mycents-data folder holding brand_db/ and keyword_db/ "
             "(default: <capstone>/test/mycents-data, i.e. ../../../test "
             "relative to this file)",
    )
    parser.add_argument(
        "--out-dir",
        default=here,
        type=pathlib.Path,
        help="where to write the CSVs (default: alongside this script)",
    )
    args = parser.parse_args()

    brands_path = args.data_root / "brand_db" / "brands.json"
    keywords_path = args.data_root / "keyword_db" / "keywords.json"
    for p in (brands_path, keywords_path):
        if not p.exists():
            sys.exit(
                f"missing source file: {p}\n"
                f"Pass --data-root pointing at the mycents-data folder "
                f"(it lives outside the server repo, in the capstone working tree)."
            )

    args.out_dir.mkdir(parents=True, exist_ok=True)
    stats: collections.Counter = collections.Counter()

    brands = load_brands(brands_path, stats)
    keywords = load_keywords(keywords_path, stats)

    print(f"writing CSVs to {args.out_dir}")
    write_csv(args.out_dir / "brands.csv",
              ["name", "category", "subcategory", "aliases", "source"], brands)
    write_csv(args.out_dir / "keywords.csv",
              ["keyword", "category", "confidence_weight", "source", "language"], keywords)

    print("\nstats")
    for k in sorted(stats):
        print(f"  {k:<38} {stats[k]}")

    print("\nbrands by category")
    for cat, n in collections.Counter(b["category"] for b in brands).most_common():
        print(f"  {cat:<20} {n}")

    print("\nkeywords by source")
    for src, n in collections.Counter(k["source"] for k in keywords).most_common():
        print(f"  {src:<20} {n}")

    live = sum(1 for k in keywords if float(k["confidence_weight"]) >= KEYWORD_MIN_CONFIDENCE)
    print(f"\nkeywords at or above the pipeline threshold "
          f"({KEYWORD_MIN_CONFIDENCE}): {live} of {len(keywords)}")
    print(f"brand match tokens (names + aliases): "
          f"{len(brands) + stats['aliases_total']}")


if __name__ == "__main__":
    main()
