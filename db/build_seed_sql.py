#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Convert the seed CSVs into plain INSERT statements, chunked small enough to
paste into the Supabase SQL Editor.

This is the *fallback* loader. The primary path is
`seed/load_reference_seed.sql`, which uses psql's \\copy and is far faster —
but \\copy is a psql meta-command and does not work in the browser SQL Editor,
hence these files.

Run order matters only in that 00_truncate.sql goes first. Everything after
that is independent, and the whole set is re-runnable.

Usage:
    python3 build_seed_sql.py [--seed-dir PATH] [--out-dir PATH] [--rows-per-file N]
"""

from __future__ import annotations

import argparse
import csv
import pathlib

# Column order per table, matching 0001_init.sql.
TABLES = {
    "products": ["name", "name_alt", "brand", "category", "subcategory",
                 "price_thb", "source", "product_ref", "url"],
    "brands":    ["name", "category", "subcategory", "aliases", "source"],
    "merchants": ["name_en", "name_th", "category", "type", "keywords", "source"],
    "shops":     ["name", "name_th", "aliases", "default_category", "source"],
}

# Columns that are numeric in the schema — emitted unquoted.
NUMERIC = {"price_thb"}
# Columns that are text[] in the schema — cast explicitly.
ARRAYS = {"aliases", "keywords"}


def lit(column: str, value: str) -> str:
    """Render one CSV cell as a SQL literal."""
    if value == "":
        return "NULL"
    if column in NUMERIC:
        return value
    escaped = value.replace("'", "''")
    if column in ARRAYS:
        return f"'{escaped}'::text[]"
    return f"'{escaped}'"


def main() -> None:
    here = pathlib.Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed-dir", type=pathlib.Path, default=here / "seed")
    parser.add_argument("--out-dir", type=pathlib.Path, default=here / "seed_sql")
    parser.add_argument("--rows-per-file", type=int, default=1000)
    args = parser.parse_args()

    args.out_dir.mkdir(parents=True, exist_ok=True)

    truncate = args.out_dir / "00_truncate.sql"
    truncate.write_text(
        "-- Run this FIRST, once, before the numbered files below.\n"
        "-- Safe to re-run: it only clears the reference tables.\n"
        "truncate table products, brands, merchants, shops;\n",
        encoding="utf-8",
    )
    print(f"  {truncate.name}")

    order = 1
    for table, columns in TABLES.items():
        csv_path = args.seed_dir / f"{table}.csv"
        if not csv_path.exists():
            print(f"  !! missing {csv_path}, skipped")
            continue

        with csv_path.open(encoding="utf-8", newline="") as fh:
            rows = list(csv.DictReader(fh))

        chunks = [rows[i:i + args.rows_per_file]
                  for i in range(0, len(rows), args.rows_per_file)]

        for n, chunk in enumerate(chunks, start=1):
            suffix = f"_part{n}" if len(chunks) > 1 else ""
            out = args.out_dir / f"{order:02d}_{table}{suffix}.sql"
            lines = [
                f"-- {table}: rows {(n - 1) * args.rows_per_file + 1}"
                f"-{(n - 1) * args.rows_per_file + len(chunk)} of {len(rows)}",
                f"insert into {table} ({', '.join(columns)}) values",
            ]
            values = [
                "  (" + ", ".join(lit(c, row.get(c, "") or "") for c in columns) + ")"
                for row in chunk
            ]
            lines.append(",\n".join(values) + ";")
            out.write_text("\n".join(lines) + "\n", encoding="utf-8")
            size_kb = out.stat().st_size / 1024
            print(f"  {out.name:28} {len(chunk):>5} rows  {size_kb:>7.0f} KB")
            order += 1

    # A verification query to run last.
    check = args.out_dir / "99_verify.sql"
    check.write_text(
        "-- Expected: products 5184, brands 1143, merchants 47, shops 4, keywords 0\n"
        "select 'products' as table_name, count(*) from products\n"
        "union all select 'brands',    count(*) from brands\n"
        "union all select 'merchants', count(*) from merchants\n"
        "union all select 'shops',     count(*) from shops\n"
        "union all select 'keywords',  count(*) from keywords\n"
        "order by table_name;\n",
        encoding="utf-8",
    )
    print(f"  {check.name}")


if __name__ == "__main__":
    main()
