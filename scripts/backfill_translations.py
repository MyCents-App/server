#!/usr/bin/env python3
"""Fill the English name columns once, from Azure Translator's free tier.

Targets, in this order:

    products.name_alt        where NULL and name contains Thai   (~4,360 rows)
    receipts.shop_name_en    where NULL and shop_name contains Thai
    expense_items.name_en    where NULL and name contains Thai

Names with no Thai script are already readable and are NOT sent out — they
are copied as-is into the English column so the row stops showing up as
work. Every pair that was actually translated is appended to
db/seed/product_translations.csv, so a reseed from the scraped JSON can put
them back with --apply-csv and never pay for them again.

Idempotent: re-running only touches rows that are still NULL.

Usage:
    uv run python scripts/backfill_translations.py --dry-run
    uv run python scripts/backfill_translations.py --limit 20
    uv run python scripts/backfill_translations.py
    uv run python scripts/backfill_translations.py --apply-csv   # no API calls

Needs AZURE_TRANSLATOR_KEY / AZURE_TRANSLATOR_REGION in server/.env (not for
--dry-run or --apply-csv). Free tier: 2M chars/month; the catalog is ~100K.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import logging
import pathlib
import re
import sys
from dataclasses import dataclass

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from app.core.config import get_settings  # noqa: E402
from app.db import session  # noqa: E402
from app.services.translation import needs_translation  # noqa: E402
from app.services.translation.azure import AzureTranslator, chunk  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
logger = logging.getLogger("backfill")

SEED_CSV = pathlib.Path(__file__).resolve().parents[1] / "db" / "seed" / "product_translations.csv"
CSV_FIELDS = ["name", "name_alt", "source"]
CSV_SOURCE = "azure-translator"

_WS = re.compile(r"\s+")


def clean(text: str) -> str:
    return _WS.sub(" ", text).strip()


@dataclass(frozen=True)
class Target:
    table: str
    key: str           # primary key column
    source_col: str    # the Thai column
    target_col: str    # the English column
    key_cast: str = "::uuid"

    @property
    def select_sql(self) -> str:
        return (
            f"select {self.key} as id, {self.source_col} as src from {self.table} "
            f"where {self.target_col} is null and {self.source_col} is not null "
            f"and btrim({self.source_col}) <> '' order by {self.key}"
        )

    @property
    def update_sql(self) -> str:
        return (
            f"update {self.table} set {self.target_col} = $2 "
            f"where {self.key} = $1{self.key_cast} and {self.target_col} is null"
        )


TARGETS = (
    Target("products", "id", "name", "name_alt"),
    Target("receipts", "id", "shop_name", "shop_name_en"),
    Target("expense_items", "id", "name", "name_en"),
)


async def fetch_pending(target: Target, limit: int | None) -> list[tuple[str, str]]:
    sql = target.select_sql + (f" limit {int(limit)}" if limit else "")
    rows = await session.fetch_all(sql)
    return [(str(r["id"]), r["src"]) for r in rows]


def split_pending(rows: list[tuple[str, str]]) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """(rows that need the API, rows that are already Latin)."""
    thai = [(i, s) for i, s in rows if needs_translation(s)]
    latin = [(i, s) for i, s in rows if not needs_translation(s)]
    return thai, latin


async def write_updates(target: Target, pairs: list[tuple[str, str]]) -> int:
    if not pairs:
        return 0
    pool = session.get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.executemany(target.update_sql, pairs)
    return len(pairs)


def append_csv(pairs: list[tuple[str, str]]) -> None:
    if not pairs:
        return
    new_file = not SEED_CSV.exists()
    with SEED_CSV.open("a", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=CSV_FIELDS)
        if new_file:
            writer.writeheader()
        for name, name_alt in pairs:
            writer.writerow({"name": name, "name_alt": name_alt, "source": CSV_SOURCE})


def load_csv() -> dict[str, str]:
    if not SEED_CSV.exists():
        sys.exit(f"{SEED_CSV} does not exist — nothing to apply")
    with SEED_CSV.open(newline="", encoding="utf-8") as fh:
        return {row["name"]: row["name_alt"] for row in csv.DictReader(fh) if row.get("name_alt")}


async def run_backfill(dry_run: bool, limit: int | None) -> None:
    settings = get_settings()
    translator: AzureTranslator | None = None
    if not dry_run:
        translator = AzureTranslator(
            key=settings.azure_translator_key, region=settings.azure_translator_region
        )

    grand_chars = 0
    try:
        for target in TARGETS:
            pending = await fetch_pending(target, limit)
            thai, latin = split_pending(pending)
            chars = sum(len(s) for _, s in thai)
            grand_chars += chars
            print(
                f"{target.table}.{target.target_col}: {len(pending)} pending — "
                f"{len(thai)} Thai ({chars:,} chars, {len(chunk([s for _, s in thai]))} requests), "
                f"{len(latin)} already Latin"
            )
            if dry_run:
                for _, s in thai[:5]:
                    print(f"    {s}")
                continue

            # Latin names first: no API, just stop them being "pending".
            n = await write_updates(target, [(i, clean(s)) for i, s in latin])
            if n:
                print(f"  copied {n} Latin name(s) as-is")

            # Then the Thai ones, one request-sized batch per transaction so
            # a failure midway keeps what was already paid for.
            done = 0
            for batch in chunk([s for _, s in thai]):
                ids = [i for i, s in thai[done:done + len(batch)]]
                translated = [clean(t) for t in translator.translate_batch(batch)]
                await write_updates(target, list(zip(ids, translated)))
                if target.table == "products":
                    append_csv(list(zip(batch, translated)))
                done += len(batch)
                print(f"  translated {done}/{len(thai)}")
                for src, dst in list(zip(batch, translated))[:2]:
                    print(f"    {src}  ->  {dst}")
    finally:
        if translator:
            translator.close()

    print(f"\ntotal characters {'that would be' if dry_run else ''} sent: {grand_chars:,}"
          f"  (free tier: 2,000,000 / month)")


async def run_apply_csv() -> None:
    mapping = load_csv()
    print(f"{len(mapping)} translation(s) in {SEED_CSV.name}")
    pool = session.get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.executemany(
                "update products set name_alt = $2 where name = $1 and name_alt is null",
                list(mapping.items()),
            )
    remaining = await session.fetch_value(
        "select count(*) from products where name_alt is null"
    )
    print(f"applied; products.name_alt still NULL: {remaining}")


async def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true", help="count rows and characters; call nothing")
    ap.add_argument("--limit", type=int, default=None, help="only the first N pending rows per table")
    ap.add_argument("--apply-csv", action="store_true",
                    help=f"restore products.name_alt from {SEED_CSV.name} without calling Azure")
    args = ap.parse_args()

    await session.open_pool()
    try:
        if args.apply_csv:
            await run_apply_csv()
        else:
            await run_backfill(dry_run=args.dry_run, limit=args.limit)
    finally:
        await session.close_pool()


if __name__ == "__main__":
    asyncio.run(main())
