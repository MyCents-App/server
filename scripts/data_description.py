# -*- coding: utf-8 -*-
"""Profile the MyCents database — the numbers behind db/DATA_DESCRIPTION.md.

Read-only. Re-run this before quoting any figure from that document: the live
user data changes with every test session, and `products` grows whenever the
learning loop writes a user correction back to the catalogue.

    cd server && uv run python scripts/data_description.py

Sections mirror DATA_DESCRIPTION.md: products by retailer and category,
subcategory coverage, name-length distribution, brands and their match tokens,
keyword counts by language, and the merchant table.
"""
import asyncio, pathlib, sys
import asyncpg

def url():
    env = pathlib.Path(__file__).resolve().parents[1] / ".env"
    for l in env.read_text().splitlines():
        if l.startswith("DATABASE_URL="):
            return l.split("=",1)[1].strip().strip('"').strip("'")
    sys.exit("no DATABASE_URL")

def table(rows, cols, widths=None):
    if not rows: print("  (none)"); return
    widths = widths or [max(len(str(c)), max(len(str(r[i])) for r in rows)) for i, c in enumerate(cols)]
    print("  " + "  ".join(str(c).ljust(w) for c, w in zip(cols, widths)))
    print("  " + "  ".join("-" * w for w in widths))
    for r in rows:
        print("  " + "  ".join(str(v).ljust(w) for v, w in zip(r, widths)))

async def main():
    c = await asyncpg.connect(url(), server_settings={"search_path":"public,extensions"})
    try:
        print("#" * 78)
        print("# MYCENTS REFERENCE DATA — DESCRIPTION")
        print("#" * 78)

        # ============ PRODUCTS ============
        print("\n\n" + "=" * 78)
        print("PRODUCTS — 5,186 rows · the stage 1 (exact) and stage 2 (fuzzy) catalogue")
        print("=" * 78)

        print("\n## Where the products came from\n")
        rs = await c.fetch("""select source::text src, count(*) n,
              round(avg(length(name)),1) avg_len,
              count(*) filter (where subcategory is not null) sub
            from products group by src order by n desc;""")
        table([(r["src"], r["n"], f"{r['n']/5186:.1%}", r["avg_len"], r["sub"]) for r in rs],
              ["retailer", "products", "share", "avg name len", "w/ subcat"])

        print("\n## Products per retailer, broken down by category\n")
        rs = await c.fetch("""select source::text src, category::text cat, count(*) n
              from products group by src, cat order by src, n desc;""")
        cur = None
        for r in rs:
            if r["src"] != cur:
                cur = r["src"]; print(f"\n  {cur}")
            print(f"     {r['cat']:<22} {r['n']:>5}")

        print("\n\n## Products per category (all retailers)\n")
        rs = await c.fetch("""select category::text cat, count(*) n,
              count(distinct brand) brands, round(avg(length(name)),1) avg_len
            from products group by cat order by n desc;""")
        table([(r["cat"], r["n"], f"{r['n']/5186:.1%}", r["brands"], r["avg_len"]) for r in rs],
              ["category", "products", "share", "distinct brands", "avg len"])

        print("\n## Products per subcategory (the 1,252 that have one)\n")
        rs = await c.fetch("""select category::text cat, subcategory sub, count(*) n
              from products where subcategory is not null
             group by cat, sub order by cat, n desc;""")
        cur = None
        for r in rs:
            if r["cat"] != cur:
                cur = r["cat"]; print(f"\n  {cur}")
            print(f"     {r['sub']:<26} {r['n']:>5}")

        print("\n\n## The 20 most-represented brands in the catalogue\n")
        rs = await c.fetch("""select brand, count(*) n, count(distinct category::text) cats,
              min(category::text) example_cat
            from products where brand is not null and brand <> '' and brand <> '#N/A'
           group by brand order by n desc limit 20;""")
        table([(r["brand"][:28], r["n"], r["cats"], r["example_cat"]) for r in rs],
              ["brand", "products", "categories", "mainly"])

        # ============ BRANDS ============
        print("\n\n" + "=" * 78)
        print("BRANDS — 189 rows · stage 0 (shop context) and stage 3 (brand lookup)")
        print("=" * 78)

        print("\n## Brands per category and subcategory\n")
        rs = await c.fetch("""select category::text cat, subcategory sub, count(*) n,
              string_agg(name, ', ' order by name) names
            from brands group by cat, sub order by cat, n desc;""")
        cur = None
        for r in rs:
            if r["cat"] != cur:
                cur = r["cat"]; print(f"\n  {cur}")
            names = r["names"]
            print(f"     {str(r['sub']):<24} {r['n']:>3}  {names[:88]}{'…' if len(names) > 88 else ''}")

        print("\n\n## Brand provenance and match tokens\n")
        rs = await c.fetch("""select source::text src, count(*) n,
              coalesce(sum(cardinality(aliases)),0) aliases,
              count(*) filter (where name ~ '[ก-๛]' or array_to_string(aliases,' ') ~ '[ก-๛]') thai
            from brands group by src order by n desc;""")
        table([(r["src"], r["n"], r["aliases"], r["n"] + r["aliases"], r["thai"]) for r in rs],
              ["source", "brands", "aliases", "match tokens", "with Thai form"])

        # ============ KEYWORDS ============
        print("\n\n" + "=" * 78)
        print("KEYWORDS — 2,313 rows · stage 4 (keyword match)")
        print("=" * 78)

        print("\n## Keywords per category, by language\n")
        rs = await c.fetch("""select category::text cat, count(*) n,
              count(*) filter (where language='th') th,
              count(*) filter (where language='en') en,
              round(avg(confidence_weight)::numeric,2) w,
              round(avg(length(keyword)),1) len
            from keywords group by cat order by n desc;""")
        table([(r["cat"], r["n"], r["th"], r["en"], f"{r['th']/r['n']:.1%}", r["w"], r["len"]) for r in rs],
              ["category", "total", "Thai", "English", "Thai share", "avg weight", "avg len"])

        print("\n## Keywords per source\n")
        rs = await c.fetch("""select source::text src, count(*) n,
              count(*) filter (where language='th') th,
              round(min(confidence_weight)::numeric,2) lo,
              round(max(confidence_weight)::numeric,2) hi
            from keywords group by src order by n desc;""")
        table([(r["src"], r["n"], r["th"], f"{r['lo']}–{r['hi']}") for r in rs],
              ["source", "keywords", "Thai", "weight range"])

        print("\n## Every Thai keyword we have, by category (all 75)\n")
        rs = await c.fetch("""select category::text cat, string_agg(keyword, ', ' order by keyword) k,
              count(*) n from keywords where language='th' group by cat order by n desc;""")
        for r in rs:
            print(f"  {r['cat']} ({r['n']})")
            print(f"     {r['k']}\n")

        # ============ MERCHANTS ============
        print("\n" + "=" * 78)
        print("MERCHANTS — 47 rows · service providers with no retail SKU")
        print("=" * 78)
        print("\n## Merchants per category and type\n")
        rs = await c.fetch("""select category::text cat, type, count(*) n,
              string_agg(name_en, ', ' order by name_en) names
            from merchants group by cat, type order by cat, n desc;""")
        cur = None
        for r in rs:
            if r["cat"] != cur:
                cur = r["cat"]; print(f"\n  {cur}")
            print(f"     {str(r['type']):<22} {r['n']:>3}  {r['names'][:82]}")
    finally:
        await c.close()

asyncio.run(main())
