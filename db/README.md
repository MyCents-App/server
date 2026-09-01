# MyCents Database (Supabase / PostgreSQL)

Implements `server/docs/db_plan.md` §5 on a single Postgres, which is
`server/docs/backend_plan.md` §2 **candidate B**. Hosted on Supabase.

**Auth is unchanged**: Firebase Auth remains the identity provider,
`users.id` *is* the Firebase UID, and Supabase Auth is not used. RLS is
enabled on every table with **no policies** — FastAPI connects as
`service_role` (which bypasses RLS) and enforces per-user access itself, so
the `anon` key reads nothing even if it leaks out of the Flutter client.

## Layout

```
server/db/
  migrations/
    0001_init.sql            full schema: 9 app tables + 5 reference tables
  build_seed_sql.py          seed CSVs -> paste-able INSERT chunks
  derive_brands.sql          rebuilds `brands` from `products`, in-database
  load_products_from_staging.sql  staged CSV upload -> products + brands
  verify_install.sql         post-install checks (run this last)
  seed/
    build_reference_seed.py  db-data/*.json  ->  CSVs
    load_reference_seed.sql  CSVs -> Postgres (idempotent, client-side \copy)
    products.csv             generated, 5,184 rows
    brands.csv               generated, 1,143 rows
    merchants.csv            generated, 47 rows
    shops.csv                generated, 4 rows
  seed_sql/                  generated fallback for the browser SQL Editor
    00_truncate.sql
    01..06_products_part*.sql
    07..08_brands_part*.sql
    09_merchants.sql
    10_shops.sql
    99_verify.sql
```

## Applying it — path A, psql (recommended)

One 5-minute client install, then the whole thing is two commands and is
repeatable. Handles all 5,184 rows in seconds.

```bash
# 1. schema
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f migrations/0001_init.sql

# 2. regenerate the CSVs from db-data/ (optional — they are committed)
cd seed && python3 build_reference_seed.py

# 3. load the reference data (truncates first, so it is re-runnable)
cd seed && psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f load_reference_seed.sql
```

`DATABASE_URL` is the Supabase **session pooler** string (Connect button in
the dashboard → `aws-<region>.pooler.supabase.com:5432`). The direct
`db.<ref>.supabase.co` host is IPv6-only and fails on many networks.

## Applying it — path C, dashboard CSV upload (what was actually used)

For a hosted project where you only have the browser, this avoids both the
psql install and pasting 1.5 MB of SQL:

1. Apply `migrations/0001_init.sql` (SQL Editor, or an MCP `apply_migration`).
2. Create the staging table — a text-only mirror of `products.csv`, so the
   dashboard importer cannot fail on type coercion:

   ```sql
   create table products_import (
     name text, name_alt text, brand text, category text, subcategory text,
     price_thb text, source text, product_ref text, url text
   );
   alter table products_import enable row level security;
   ```

3. **Table Editor → `products_import` → Import data from CSV** →
   `server/db/seed/products.csv` (5,184 rows).
4. Run `load_products_from_staging.sql`. It casts staging into `products`,
   derives `brands`, refuses to finish if the counts are wrong, and drops the
   staging table.
5. Run `verify_install.sql`.

`merchants` (47) and `shops` (4) are small enough to insert directly from
`seed_sql/09_merchants.sql` and `seed_sql/10_shops.sql`.

## Applying it — path B, browser SQL Editor (no install)

`load_reference_seed.sql` uses psql's `\copy`, which is a client meta-command
and does **not** run in the SQL Editor. Use the pre-generated chunks instead:

1. Paste `migrations/0001_init.sql` into the SQL Editor and run it.
2. Paste `seed_sql/00_truncate.sql` and run it.
3. Paste `seed_sql/01_...` through `seed_sql/10_...` in order, running each.
   Largest chunk is ~356 KB.
4. Paste `seed_sql/99_verify.sql` — expect products 5184, brands 1143,
   merchants 47, shops 4, keywords 0.

Regenerate the chunks after changing the CSVs with
`python3 build_seed_sql.py`.

### brands does not need loading

`brands` is a pure function of `products`, so instead of importing
`brands.csv` you can run `derive_brands.sql` — it rebuilds the table
in-database with the same grouping rules as `build_reference_seed.py`.
Verified to produce a byte-identical 1,143 rows. Re-run it any time
`products` changes.

## What is in the reference tables

Everything comes from `db-data/` — nothing invented, nothing sourced from
elsewhere in the project.

| Table | Rows | Source | Pipeline stage |
|---|---|---|---|
| `products` | 5,184 | `MyCents Product Data/products.json` (1,250) + `7-eleven/7eleven_products_full.json` (3,934) | 1 (exact), 2 (fuzzy) |
| `brands` | 1,143 | derived: distinct `products.brand` → dominant category | 3 (brand lookup) |

| `merchants` | 47 | `MyCents Product Data/merchants.json` | 3–4 (service categories) |
| `shops` | 4 | derived: the retailers present in the data | 0 (fast path), 6 (fallback) |
| `keywords` | 0 | **no keyword data exists in `db-data/`** | 4 (keyword match) |

`products` by source: 7-Eleven 3,934 · Makro 861 · Big C 240 · Watsons 149.
By category: Food & Dining 1,775 · Shopping 1,548 · Health & Wellness 1,125 ·
Groceries 627 · Education 109.

### Field mapping (db_plan.md §4 → §5 target shape)

| Source field | Column | Note |
|---|---|---|
| `name_th` | `name` | Thai name — what OCR actually reads |
| `name_en` | `name_alt` | dropped when identical to `name` |
| `product_id` / `product_code` | `product_ref` | watsons-th uses `product_code` |
| `price_thb` | `price_thb` | `numeric(12,2)`, nullable |
| — | `subcategory` | left `null` per §7 step 2 |
| `confidence` | *dropped* | §4: confidence is a pipeline concept, not reference data |

All text fields are whitespace-normalized on import: newlines, tabs and
non-breaking spaces collapse to single spaces. This is not cosmetic — several
7-Eleven names contain U+00A0, and OCR emits an ordinary space, so a raw
`\xa0` would silently defeat the stage-1 exact match for those products. Five
names also contained literal newlines, which many CSV importers mishandle.

## Supabase linter expectations

`get_advisors(type: "security")` reports `rls_enabled_no_policy` (INFO) for
every table. **This is intended**, not a finding to fix: RLS is on with no
policies precisely so only `service_role` can read, and the `anon` key cannot.
Adding permissive policies would defeat the design. If Supabase Auth is
adopted later, replace this with `auth.uid()`-based policies.

The one real finding, `function_search_path_mutable` on `set_updated_at`, is
fixed — the function pins `search_path = pg_catalog`.

## Gotcha for the backend: search_path

Because `pg_trgm` lives in the `extensions` schema on Supabase, `similarity()`
and the `%` operator **do not resolve** from a plain connection. Stage-2 fuzzy
matching will fail with *"function similarity(text, unknown) does not exist"*
unless the session does one of:

```sql
set search_path = public, extensions;      -- per session/connection
```

```sql
select extensions.similarity(name, $1) ... -- or schema-qualify each call
```

For SQLAlchemy/asyncpg, set it once on connect (e.g. asyncpg's
`server_settings={'search_path': 'public,extensions'}`) rather than per query.

## Known data-quality caveats

Carried deliberately rather than silently patched:

1. **149 Watsons products have no Thai name.** The Watsons dumps are
   English-only, so `name` falls back to `name_en` for those rows. They will
   never match Thai OCR output at stage 1.
2. **121 Big C products have no price**, and `name_alt` is empty for all
   7-Eleven, Big C and Watsons rows (only Makro published both languages).
3. **141 of 1,143 brands span more than one category**; 32 of those have no
   clear majority (<60%). The derivation takes the most frequent category,
   which is sometimes wrong — e.g. `BabyLove` resolves to *Food & Dining*
   because of how its 7-Eleven items were categorized, when *Health &
   Wellness* is the sensible answer. Treat derived brands as a starting point
   for stage 3, not ground truth.
4. **50 brands existed under two spellings** differing only in case
   (`BABYLOVE` / `BabyLove`). These are merged into one row, with the losing
   spelling kept in `aliases`.
5. **18 brand names carry a trailing number** (`SUESAT 140`, `Jasmine 468`).
   Left as-is: the number is not the price, so there is no safe rule for
   stripping it.
6. **`shops.default_category` is derived from catalog composition, not receipt
   behaviour.** 7-Eleven lands on *Shopping* only because the scrape covered
   the supermarket landing page (kitchenware, appliances, gift). A real
   7-Eleven receipt is overwhelmingly *Food & Dining* — **review this row
   before the step-0 fast path relies on it.**
7. **`shops.name_th` and `shops.aliases` are empty.** `db-data/` has no Thai
   shop names or aliases, and step 0 needs them to match Thai receipt headers.
8. **861 Makro rows carry `makro_leaf_category`**, which is not loaded. It is
   the raw material for the `subcategory` backfill described in §7 step 2.

## Schema notes

Departures from `db schema 2.pdf`, beyond the ones `db_plan.md` already
specifies:

- `varchar` surrogate keys → `uuid`; `users.id` stays `text` (Firebase UID).
- `float` money → `numeric(12,2)` — float sums drift against receipt totals.
- Free-text status/category columns → real enums. Enum *values* follow
  `db_plan.md` §5 and the Flutter enums verbatim (`'rejectedOnce'`, not
  `'rejected_once'`) so no mapping layer is needed between Dart, FastAPI and
  Postgres.
- `rag_insights.context_json` → `jsonb` (was `text`).
- `users.email` is `text` with a unique index on `lower(email)`, rather than
  `citext`. Same behaviour, but no dependency on an extension that Supabase
  installs outside `public`.
- Only `pg_trgm` is required. It is created `with schema extensions` and the
  migration sets `search_path = public, extensions`, so `gin_trgm_ops`
  resolves whether or not Supabase already enabled it — without this, the
  trigram index DDL fails on Supabase with "operator class gin_trgm_ops does
  not exist". `gen_random_uuid()` is core in PostgreSQL 13+, so `pgcrypto` is
  not needed.
- `expense_items.quantity` **added**, nullable — extraction produces it
  (`backend_plan.md` §2 `Item.quantity`) and neither the PDF nor §5 has it.
- `notifications.related_friendship_id` kept from the PDF's
  `ref_friendship_id`; §5 dropped it, but `friendRequest` notifications
  need it.
- PDF-only fields kept as nullable: `bill_splits.title` / `split_method` /
  `due_date`, `notifications.title` / `body`, `receipts.ocr_raw_text`.

Not carried, per `db_plan.md`: `bill_split_members` and `bill_split_items`
(collapsed into `assignments`, one row per item+assignee), the
`amount_owed` / `amount_paid` / `settled_at` payment columns (§3.4 —
visibility only, no payments), and `products.confidence` (§4).

`Education` is included in the `expense_category` enum: the 7-Eleven scrape
has 109 real Education items (stationery, school goods), so §4's "Education
has no retail products" is out of date.

## Supabase free plan

500 MB database · 1 GB storage · 5 GB egress · 2 active projects ·
**projects pause after one week of inactivity**. This data is a few MB, so
the pause is the only limit that will ever matter — open the dashboard weekly,
and the day before any demo.
