#!/usr/bin/env python3
"""Measure end-to-end categorization coverage on real, human-verified items.

Runs the full 6-stage pipeline over the item names in
test/overfit-test/dataset/gold/*.json — receipts that were OCR'd by Surya and
then human-verified, so these are the exact strings production will see.

Reports which stage resolved each item. The headline number is the share that
reaches stage 6 (user review): that is the manual work the product is asking
of its users, and it is the number to drive down.

Usage:
    uv run python scripts/measure_pipeline_coverage.py [--show-review N]
"""

from __future__ import annotations

import argparse
import asyncio
import collections
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from app.db import session  # noqa: E402
from app.services.categorization import classifier, pipeline, reference, shop_context  # noqa: E402

GOLD_DIR = (
    pathlib.Path(__file__).resolve().parents[2]
    / "test" / "overfit-test" / "dataset" / "gold"
)

STEP_LABEL = {
    0: "0 shop context",
    1: "1 product exact",
    2: "2 product fuzzy",
    3: "3 brand/merchant",
    4: "4 keyword",
    5: "5 ml (stub)",
    6: "6 USER REVIEW",
}


def load_gold_names() -> list[tuple[str, str | None]]:
    """(item_name, shop_name) pairs — the shop drives the step-0 fallback."""
    if not GOLD_DIR.exists():
        sys.exit(f"gold corpus not found at {GOLD_DIR}")
    pairs = []
    for path in sorted(GOLD_DIR.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        shop = (data.get("shop_name") or "").strip() or None
        for item in data.get("items", []):
            if (item.get("name") or "").strip():
                pairs.append((item["name"].strip(), shop))
    return pairs


async def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--show-review", type=int, default=25,
                    help="how many unresolved items to print")
    args = ap.parse_args()

    pairs = load_gold_names()
    # Keep one shop per distinct item name (first seen) so the comparison
    # against the earlier no-shop run stays like-for-like.
    seen: dict[str, str | None] = {}
    for name, shop in pairs:
        seen.setdefault(name, shop)
    distinct = sorted(seen)

    await session.open_pool()
    await reference.load()
    await classifier.load()
    print(f"reference cache: {reference.get().stats()}\n")

    matches = [await pipeline.categorize_one(n, shop_context.resolve(seen[n]))
               for n in distinct]
    await session.close_pool()

    by_step: collections.Counter = collections.Counter()
    for m in matches:
        by_step[(m.step, m.method)] += 1

    total = len(matches)
    print(f"distinct item names: {total}\n")
    print("resolved by stage")
    for step in (0, 1, 2, 3, 4, 5, 6):
        n = sum(c for (s, _), c in by_step.items() if s == step)
        bar = "#" * round(44 * n / total)
        print(f"  {STEP_LABEL[step]:<18} {n:>4}  {100*n/total:5.1f}%  {bar}")

    auto = sum(1 for m in matches if not m.needs_review and m.category)
    excluded = sum(1 for m in matches if m.method == "tax_line_excluded")
    review = sum(1 for m in matches if m.needs_review)
    print(f"\nauto-categorized : {auto:>4}  ({100*auto/total:.1f}%)")
    print(f"tax lines excluded: {excluded:>4}")
    print(f"needs review     : {review:>4}  ({100*review/total:.1f}%)")

    print("\nmethod breakdown")
    for (step, method), n in sorted(by_step.items()):
        print(f"  step {step}  {method:<22} {n}")

    if args.show_review:
        print(f"\nfirst {args.show_review} items falling to stage 6:")
        shown = [m for m in matches if m.needs_review][: args.show_review]
        for m in shown:
            print(f"    {m.item_name[:60]}")


if __name__ == "__main__":
    asyncio.run(main())
