#!/usr/bin/env python3
"""Derive the stage-2 (fuzzy match) similarity threshold from real data.

Why this script exists
----------------------
The prototype categorizer (test/backend/categorizer.py) used rapidfuzz
`token_sort_ratio >= 85`. Stage 2 now runs on Postgres `pg_trgm`, whose
`similarity()` is a *different metric on a different scale* — trigram overlap,
not token-sorted edit ratio. Carrying 85 across (or any hand-picked number)
would be guesswork, and the threshold directly controls the two failure modes
that matter:

  * too low  -> confident wrong categories the user must hunt down and fix
  * too high -> everything falls through to step 6, and the "automatic"
                categorization the product promises does not happen

Corpus
------
test/overfit-test/dataset/gold/*.json — item names from receipts that were
OCR'd by Surya and then human-verified. These are exactly the strings stage 2
will see in production, including the OCR damage.

Reading the output
------------------
For each distinct gold item name we ask Postgres for its best product match
and print the similarity. The interesting number is not the mean — it is
where genuine matches stop and coincidental trigram overlap begins. Scan the
banded samples and pick the cut just above the band where the matches stop
being the same product.

Usage:
    uv run python scripts/tune_fuzzy_threshold.py [--limit N] [--probe 0.35]
"""

from __future__ import annotations

import argparse
import asyncio
import collections
import json
import pathlib
import sys

import asyncpg

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from app.core.config import get_settings  # noqa: E402

GOLD_DIR = (
    pathlib.Path(__file__).resolve().parents[2]
    / "test" / "overfit-test" / "dataset" / "gold"
)

# Lines the extraction engine emits that are not products. Stage 2 must never
# be asked to categorize these; they are counted and excluded so they do not
# pollute the threshold.
NON_PRODUCT_TOKENS = ("vat", "tax", "ภาษี", "ส่วนลด", "ยอดสุทธิ", "รวม")


def load_gold_names() -> list[str]:
    if not GOLD_DIR.exists():
        sys.exit(f"gold corpus not found at {GOLD_DIR}")
    names: list[str] = []
    for path in sorted(GOLD_DIR.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        for item in data.get("items", []):
            name = (item.get("name") or "").strip()
            if name:
                names.append(name)
    return names


def is_non_product(name: str) -> bool:
    low = name.lower()
    return any(tok in low for tok in NON_PRODUCT_TOKENS)


async def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--limit", type=int, default=0, help="cap distinct names probed")
    ap.add_argument("--probe", type=float, default=0.15,
                    help="pg_trgm.similarity_threshold used while probing; set low "
                         "so we can SEE the weak matches we intend to reject")
    args = ap.parse_args()

    raw = load_gold_names()
    products = [n for n in raw if not is_non_product(n)]
    distinct = sorted(set(products))
    if args.limit:
        distinct = distinct[: args.limit]

    print(f"gold item names: {len(raw)} total, "
          f"{len(raw) - len(products)} non-product lines excluded, "
          f"{len(distinct)} distinct probed\n")

    settings = get_settings()
    conn = await asyncpg.connect(settings.database_url, statement_cache_size=0)
    await conn.execute(f"set search_path = {settings.db_search_path};")
    await conn.execute(f"set pg_trgm.similarity_threshold = {args.probe};")

    exact = 0
    rows: list[tuple[str, str | None, str | None, float]] = []

    for name in distinct:
        hit = await conn.fetchrow(
            "select category from products "
            " where lower(name) = lower($1) or lower(name_alt) = lower($1) limit 1;",
            name,
        )
        if hit:
            exact += 1
            continue

        best = await conn.fetchrow(
            "select name, category, similarity(name, $1) as sim "
            # Single %, not %%: asyncpg uses $N placeholders and does no
            # %-formatting, so %% would reach Postgres literally.
            "  from products where name % $1 "
            " order by sim desc limit 1;",
            name,
        )
        if best:
            rows.append((name, best["name"], best["category"], float(best["sim"])))
        else:
            rows.append((name, None, None, 0.0))

    await conn.close()

    print(f"stage 1 (exact) already resolves : {exact}/{len(distinct)}")
    print(f"reaching stage 2                 : {len(rows)}\n")

    bands = [(0.8, 1.01), (0.6, 0.8), (0.5, 0.6), (0.4, 0.5),
             (0.3, 0.4), (0.15, 0.3), (0.0, 0.15)]
    counts: collections.Counter = collections.Counter()
    for _, _, _, sim in rows:
        for lo, hi in bands:
            if lo <= sim < hi:
                counts[(lo, hi)] += 1
                break

    print("similarity distribution of best match")
    total = len(rows) or 1
    for lo, hi in bands:
        n = counts[(lo, hi)]
        bar = "#" * round(40 * n / total)
        print(f"  {lo:.2f}-{hi:<4.2f} {n:>4}  {bar}")

    print("\nsamples per band (item  ->  best product match)")
    for lo, hi in bands:
        sample = [r for r in rows if lo <= r[3] < hi][:4]
        if not sample:
            continue
        print(f"\n  [{lo:.2f}-{hi:.2f}]")
        for name, match, cat, sim in sample:
            print(f"    {sim:.3f}  {name[:38]:<38} -> {str(match)[:44]} [{cat}]")

    print("\ncoverage if the threshold were set at:")
    for t in (0.75, 0.6, 0.5, 0.45, 0.4, 0.35, 0.3):
        n = sum(1 for _, _, _, s in rows if s >= t)
        pct = 100 * (exact + n) / len(distinct)
        print(f"  >= {t:.2f}  ->  {n:>4} of {len(rows)} fuzzy resolve  "
              f"({pct:.0f}% of all items auto-categorized through stage 1+2)")


if __name__ == "__main__":
    asyncio.run(main())
