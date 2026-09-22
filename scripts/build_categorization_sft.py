#!/usr/bin/env python3
"""Build the SFT dataset for the Qwen categorization model from the database.

The labelled data we actually have is item-level, not receipt-level:

    products     5,200 rows   name (+name_alt) -> category, 24% subcategory
    keywords       218 rows   curated keyword  -> category + subcategory
    brands/merchants          shop name        -> category (single-category shops)
    expense_items   55 rows   real, user-confirmed, on 15 confirmed receipts

The model is prompted per RECEIPT (shop + all items), so receipts are
synthesised: items sampled from one retailer's catalog become a basket at
that retailer; curated keywords become baskets at an unknown shop;
single-category brands become a visit to that shop. The 55 real items are
too few to train on and too precious to waste — they are the validation set,
whole receipts, and never appear in training.

Products are split 90/10 BEFORE baskets are built, so every product in a
validation basket is one the model never saw. Same for keywords.

Coverage is honest about its holes: the catalog has no Transport, Bills &
Utilities or Entertainment rows at all (0/0/1), and no subcategory for any
7-Eleven row. Those categories are learnable only from the keyword and brand
examples, and a subcategory on a 7-Eleven basket is unlearnable from this
data. CATEGORIZATION.md says what to do about it.

Usage:
    uv run python scripts/build_categorization_sft.py [--out DIR] [--seed 7]

Connects with DATABASE_URL from the environment or server/.env — nothing
else from .env is needed, so a read-only DSN on its own is enough (the
`sft_reader` role exists for exactly this; see engine/train/CATEGORIZATION.md §0).
Writes categorize_train.jsonl / categorize_val.jsonl, one {"messages": [...],
"meta": {...}} per line, in the same chat format as the extraction SFT set.
"""

from __future__ import annotations

import argparse
import asyncio
import collections
import json
import os
import pathlib
import random
import sys

import asyncpg

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
# The prompt module lives with the engine so training and serving share it.
# Appended, not inserted: engine/train has its own `app` package that must
# not shadow the server's.
sys.path.append(str(pathlib.Path(__file__).resolve().parents[2] / "engine" / "train"))

from app.db import session  # noqa: E402
from categorize_prompts import CATEGORIES, build_messages  # noqa: E402

DEFAULT_OUT = pathlib.Path(__file__).resolve().parents[2] / "engine" / "train" / "data"

# What a basket from each catalog source is labelled as coming from. The
# scraped names are retailer sites; the till prints these.
SHOP_FOR_SOURCE = {
    "7-eleven-allonline": ["7-Eleven", "7-ELEVEN", "CP ALL, 7-Eleven", "เซเว่น อีเลฟเว่น"],
    "makro-pro": ["Makro", "MAKRO", "แม็คโคร"],
    "bigc": ["Big C", "BIG C SUPERCENTER", "บิ๊กซี"],
    "watsons-th": ["Watsons", "WATSONS", "วัตสัน"],
}

# Baskets per source, sized to the catalog: enough that every product
# appears in several different baskets, not so many that 7-Eleven drowns
# everything else.
BASKETS_PER_PRODUCT = 3
BASKET_SIZE = (1, 12)          # uniform; real 7-Eleven receipts are 1-8 items
KEYWORD_BASKET_SIZE = (1, 6)
VAL_FRACTION = 0.10


def _sub(cat: str, sub: str | None) -> str | None:
    """Only subcategories the app knows; anything else is null."""
    return sub if sub in CATEGORIES.get(cat, []) else None


async def load_products() -> list[dict]:
    rows = await session.fetch_all(
        """
        select name, name_alt, category, subcategory, source
          from products
         where category is not null
           and (source <> 'user_added' or cardinality(confirmed_by) >= 2)
        """
    )
    return [dict(r) for r in rows]


async def load_keywords() -> list[dict]:
    rows = await session.fetch_all(
        """
        select keyword, category, subcategory, confidence_weight as weight
          from keywords
         where subcategory is not null and coalesce(confidence_weight, 0) >= 0.7
        """
    )
    return [dict(r) for r in rows]


async def load_brands() -> list[dict]:
    # Only shops that sell ONE category (the step-0 allowlist); a mixed
    # basket shop teaches nothing about its items.
    from app.services.categorization.shop_context import SINGLE_CATEGORY_SUBCATEGORIES
    rows = await session.fetch_all(
        "select name, category, subcategory, aliases from brands where category is not null"
    )
    return [dict(r) for r in rows if r["subcategory"] in SINGLE_CATEGORY_SUBCATEGORIES]


async def load_real_receipts() -> list[dict]:
    rows = await session.fetch_all(
        """
        select r.id, r.shop_name, ei.name, ei.name_en, ei.category, ei.subcategory
          from expense_items ei
          join receipts r on r.id = ei.receipt_id
         where r.status = 'confirmed' and ei.category is not null
         order by r.id, ei.created_at, ei.id
        """
    )
    by_receipt: dict[str, dict] = collections.OrderedDict()
    for r in rows:
        rec = by_receipt.setdefault(str(r["id"]), {"shop": r["shop_name"], "items": [], "labels": []})
        rec["items"].append({"name": r["name"], "name_en": r["name_en"]})
        rec["labels"].append((r["category"], _sub(r["category"], r["subcategory"])))
    return list(by_receipt.values())


def product_baskets(products: list[dict], rng: random.Random) -> list[dict]:
    by_source: dict[str, list[dict]] = collections.defaultdict(list)
    for p in products:
        by_source[p["source"]].append(p)
    out = []
    for source, rows in by_source.items():
        shops = SHOP_FOR_SOURCE.get(source)
        if not shops:
            continue
        n_baskets = max(1, len(rows) * BASKETS_PER_PRODUCT // (sum(BASKET_SIZE) // 2))
        for _ in range(n_baskets):
            k = min(len(rows), rng.randint(*BASKET_SIZE))
            picks = rng.sample(rows, k)
            items, labels = [], []
            for p in picks:
                # Sometimes the English name is known (a catalog hit on the
                # backend), sometimes not; the model must cope with both.
                en = p["name_alt"] if p["name_alt"] and rng.random() < 0.5 else None
                items.append({"name": p["name"], "name_en": en})
                labels.append((p["category"], _sub(p["category"], p["subcategory"])))
            out.append({"shop": rng.choice(shops), "items": items, "labels": labels, "kind": source})
    return out


def keyword_baskets(keywords: list[dict], rng: random.Random) -> list[dict]:
    out = []
    n = max(1, len(keywords) * BASKETS_PER_PRODUCT // 3)
    for _ in range(n):
        k = min(len(keywords), rng.randint(*KEYWORD_BASKET_SIZE))
        picks = rng.sample(keywords, k)
        out.append({
            "shop": None,
            "items": [{"name": kw["keyword"], "name_en": None} for kw in picks],
            "labels": [(kw["category"], _sub(kw["category"], kw["subcategory"])) for kw in picks],
            "kind": "keyword",
        })
    return out


def brand_visits(brands: list[dict], keywords: list[dict], rng: random.Random) -> list[dict]:
    """A visit to a single-category shop: the shop name is the signal."""
    by_cat: dict[str, list[dict]] = collections.defaultdict(list)
    for kw in keywords:
        by_cat[kw["category"]].append(kw)
    out = []
    for b in brands:
        names = [b["name"], *(b["aliases"] or [])]
        pool = by_cat.get(b["category"], [])
        for _ in range(2):
            k = rng.randint(1, 4)
            picks = rng.sample(pool, min(k, len(pool))) if pool else []
            items = [{"name": kw["keyword"], "name_en": None} for kw in picks] or \
                    [{"name": b["name"], "name_en": None}]
            labels = [(b["category"], _sub(b["category"], kw["subcategory"])) for kw in picks] or \
                     [(b["category"], _sub(b["category"], b["subcategory"]))]
            out.append({"shop": rng.choice(names), "items": items, "labels": labels, "kind": "brand"})
    return out


async def _open_pool() -> None:
    """DATABASE_URL alone is enough. app.db.session.open_pool() goes through
    Settings, which also insists on the Firebase fields — a needless demand
    on a machine that only builds a dataset."""
    dsn = os.environ.get("DATABASE_URL")
    if not dsn:
        env = pathlib.Path(__file__).resolve().parents[1] / ".env"
        if env.exists():
            for line in env.read_text().splitlines():
                if line.startswith("DATABASE_URL="):
                    dsn = line.split("=", 1)[1].strip().strip('"').strip("'")
    if not dsn:
        sys.exit("DATABASE_URL is not set (environment or server/.env)")
    session._pool = await asyncpg.create_pool(
        dsn=dsn, min_size=1, max_size=2, statement_cache_size=0,
        server_settings={"search_path": "public,extensions"},
    )


def to_record(basket: dict) -> dict:
    return {
        "messages": build_messages(basket["shop"], basket["items"], basket["labels"]),
        "meta": {"kind": basket["kind"], "n_items": len(basket["items"])},
    }


def write(path: pathlib.Path, records: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        for r in records:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")


async def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=pathlib.Path, default=DEFAULT_OUT)
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args()
    rng = random.Random(args.seed)

    await _open_pool()
    try:
        products, keywords, brands, real = await asyncio.gather(
            load_products(), load_keywords(), load_brands(), load_real_receipts()
        )
    finally:
        await session.close_pool()

    rng.shuffle(products); rng.shuffle(keywords)
    p_cut, k_cut = int(len(products) * VAL_FRACTION), int(len(keywords) * VAL_FRACTION)
    p_val, p_train = products[:p_cut], products[p_cut:]
    k_val, k_train = keywords[:k_cut], keywords[k_cut:]

    train = product_baskets(p_train, rng) + keyword_baskets(k_train, rng) + brand_visits(brands, k_train, rng)
    val = product_baskets(p_val, rng) + keyword_baskets(k_val, rng)
    val_real = [{**r, "kind": "real"} for r in real]
    rng.shuffle(train); rng.shuffle(val)

    write(args.out / "categorize_train.jsonl", [to_record(b) for b in train])
    write(args.out / "categorize_val.jsonl", [to_record(b) for b in val + val_real])

    def summary(baskets):
        kinds = collections.Counter(b["kind"] for b in baskets)
        cats = collections.Counter(c for b in baskets for c, _ in b["labels"])
        subs = sum(1 for b in baskets for _, s in b["labels"] if s)
        total = sum(len(b["labels"]) for b in baskets)
        return f"{len(baskets)} receipts, {total} items ({subs} with subcategory)\n    kinds {dict(kinds)}\n    categories {dict(cats)}"

    print(f"products {len(products)} (val {len(p_val)}), keywords {len(keywords)} (val {len(k_val)}), "
          f"brands {len(brands)}, real receipts {len(real)}")
    print("train:", summary(train))
    print("val  :", summary(val + val_real))
    print(f"wrote {args.out}/categorize_{{train,val}}.jsonl")


if __name__ == "__main__":
    asyncio.run(main())
