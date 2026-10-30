# MyCents Database (Supabase / PostgreSQL)

Implements `server/docs/db_plan.md` §5 on a single Postgres, which is
`server/docs/backend_plan.md` §2 **candidate B**. Hosted on Supabase.

For what is actually *in* the tables — counts, provenance, distributions and
known gaps — see [`DATA_DESCRIPTION.md`](./DATA_DESCRIPTION.md).

**Auth is unchanged**: Firebase Auth remains the identity provider,
`users.id` *is* the Firebase UID, and Supabase Auth is not used. RLS is
enabled on every table with **no policies** — FastAPI connects as
`service_role` (which bypasses RLS) and enforces per-user access itself, so
the `anon` key reads nothing even if it leaks out of the Flutter client.

## Scope: the plan, and only the plan

`db_plan.md` §5 is the authority for the schema and §7 for the data. Where
`db schema 2.pdf` has a column §5 does not list, **the column is not carried**
— §5 argues its real deletions (payment fields §3.4, `products.confidence` §4)
and simply omits the rest. Concretely, these are absent by design:

- `receipts.ocr_raw_text` — §5 moved OCR text to `receipt_images`, per-image,
  so long receipts keep page provenance
- `bill_splits.title` / `total_amount` / `currency` / `split_method` / `due_date`
- `notifications.title` / `body`, and any friendship pointer — §3.5
  restructured notifications toward denormalized fields, and `actor_user_id`
  identifies a `friendRequest`'s sender
- **no `shops` table** — thesis §3.5 describes one, `db_plan.md` §5 does not
  define it, so the step-0 shop-name fast path is not implemented

## Layout

```
server/db/
  migrations/
    0001_init.sql            full schema: 9 app tables + 4 reference tables
    0002_serving_path.sql    'Bills' -> 'Bills & Utilities'; receipts.tax_amount
                             + basket_discount
    0002_verify.sql          pre/post checks for 0002 (read-only, re-runnable)
    0003_categorization_sources.sql  data_source += wikidata, google-taxonomy
    0004_review_stage_items.sql      expense_items.category nullable
                                     (null = awaiting user review)
    0005_shop_context_step.sql       pipeline_step 0..6 (0 = shop context)
    0006_user_expense_lines.sql      view netting accepted bill-split shares
  build_seed_sql.py          seed CSVs -> paste-able INSERT chunks
  load_products.ps1          products.csv -> PostgREST, from your own machine
  load_products_from_staging.sql  staged CSV upload -> products (alternative)
  verify_install.sql         post-install checks (run this last)
  README.md                  this file
  DATABASE.md                how to connect, what's inside
  HANDOVER.md                decisions, caveats, next steps
  seed/
    build_reference_seed.py  db-data/*.json  ->  CSVs
    load_reference_seed.sql  CSVs -> Postgres (idempotent, client-side \copy)
    products.csv             generated, 5,184 rows
    merchants.csv            generated, 47 rows
  seed_sql/                  generated fallback for the browser SQL Editor
```

`db/seed_sql/` is gitignored — it's derived from the CSVs. Regenerate with
`python3 build_seed_sql.py`.

## Applying it — path A, PowerShell straight to PostgREST (what was used)

Needs only your own terminal and internet — no psql install, no dashboard
clicking. Apply the schema first (SQL Editor or MCP `apply_migration`), then:

```powershell
cd server\db
.\load_products.ps1            # prompts for the service_role key
```

Posts all 5,184 rows in batches of 500; takes about 5 seconds. Re-run with
`-Truncate` to reload from scratch. `merchants` is small enough to paste from
`seed_sql/07_merchants.sql`.

## Applying it — path B, psql

```bash
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f migrations/0001_init.sql
cd seed && python3 build_reference_seed.py          # optional, CSVs are committed
cd seed && psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f load_reference_seed.sql
```

`DATABASE_URL` is the Supabase **session pooler** string (Connect button →
`aws-<region>.pooler.supabase.com:5432`). The direct `db.<ref>.supabase.co`
host is IPv6-only and fails on many networks.

## Applying it — path C, dashboard CSV upload

`load_reference_seed.sql` uses psql's `\copy`, which does **not** run in the
browser SQL Editor. For a hosted project with only a browser:

1. Apply `migrations/0001_init.sql` (SQL Editor, or MCP `apply_migration`).
2. Create a text-only staging mirror, so the importer can't fail on type
   coercion:

   ```sql
   create table products_import (
     name text, name_alt text, brand text, category text, subcategory text,
     price_thb text, source text, product_ref text, url text
   );
   alter table products_import enable row level security;
   ```

3. **Table Editor → `products_import` → Import data from CSV** →
   `seed/products.csv` (5,184 rows).
4. Run `load_products_from_staging.sql` — casts staging into `products`,
   refuses to finish if the count is wrong, drops the staging table.
5. `merchants` (47 rows) is small enough to paste from `seed_sql/07_merchants.sql`.
6. Run `verify_install.sql`.

## What is in the reference tables

Everything comes from `db-data/`, and only the three files `db_plan.md` §7
names.

| Table | Rows | Source | Pipeline stage |
|---|---|---|---|
| `products` | 5,186 | `MyCents Product Data/products.json` (1,250) + `7-eleven/7eleven_products_full.json` (3,934) | 1 exact, 2 fuzzy |
| `merchants` | 47 | `MyCents Product Data/merchants.json` | 3–4, services |
| `brands` | **189** | `test/mycents-data/brand_db/brands.json` | 0 shop context, 3 brand lookup |
| `keywords` | **2,313** | `test/mycents-data/keyword_db/keywords.json` + `seed/keywords_gap_fill.json` | 4 keyword match |

**All four stages have data.** brands/keywords are built by
`seed/build_categorization_seed.py` (which reads `test/mycents-data` from the
capstone working tree via `--data-root`) and loaded by
`seed/load_categorization_seed.sql`.

`keywords_gap_fill.json` closes a documented gap: 69 of the 137 keywords
specified by `test/MyCents_Data_Collection_Guide.md` §1.3 were never entered.
48 were added; the ambiguous ones are listed with reasons in the file's
`_skipped` block. It also carries two corrections — `detergent` and `tissue`
were filed under Food & Dining despite being non-edible household goods
(their Thai equivalents were already filed correctly under Groceries).

`products` by source: 7-Eleven 3,934 · Makro 861 · Big C 240 · Watsons 149.
By category: Food & Dining 1,775 · Shopping 1,548 · Health & Wellness 1,125 ·
Groceries 627 · Education 109.

Not read, deliberately: the `*_products_sample.json` files elsewhere in
`db-data/`. They hold ~80 products the named files don't, but their categories
came from the superseded keyword-guessing `categorize()` rather than each
retailer's own taxonomy — and §7 does not name them.

### Field mapping (db_plan.md §4 → §5 target shape)

| Source field | Column | Note |
|---|---|---|
| `name_th` | `name` | Thai name — what OCR actually reads |
| `name_en` | `name_alt` | dropped when identical to `name` |
| `product_id` / `product_code` | `product_ref` | watsons-th uses `product_code` |
| `price_thb` | `price_thb` | `numeric(12,2)`, nullable |
| — | `subcategory` | left `null` per §7 step 2 |
| `confidence` | *dropped* | §4: a pipeline concept, not reference data |

All text fields are whitespace-normalized on import: newlines, tabs and
non-breaking spaces collapse to single spaces. Not cosmetic — several
7-Eleven names contain U+00A0, and OCR emits an ordinary space, so a raw
`\xa0` would silently defeat the stage-1 exact match. Five names also
contained literal newlines, which many CSV importers mishandle.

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
matching fails with *"function similarity(text, unknown) does not exist"*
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
   7-Eleven, Big C and Watsons rows — only Makro published both languages.
3. **101 products have no brand at all**, and one carries the literal string
   `#N/A` from a spreadsheet error in the scrape.
4. **18 brand values carry a trailing number** (`SUESAT 140`, `Jasmine 468`).
   Left as-is: the number is not the price, so there is no safe rule for
   stripping it.
5. **861 Makro rows carry `makro_leaf_category`**, which is not loaded. It is
   the raw material for the `subcategory` backfill described in §7 step 2.

## Schema notes

Departures from `db schema 2.pdf` beyond the ones `db_plan.md` specifies —
type choices, not column choices:

- `varchar` surrogate keys → `uuid`; `users.id` stays `text` (Firebase UID).
- `float` money → `numeric(12,2)` — float sums drift against receipt totals.
- Free-text status/category columns → real enums. Enum *values* follow
  `db_plan.md` §5 and the Flutter enums verbatim (`'rejectedOnce'`, not
  `'rejected_once'`) so no mapping layer is needed between Dart, FastAPI and
  Postgres.
- `rag_insights.context_json` → `jsonb` (was `text`).
- `users.email` is `text` with a unique index on `lower(email)` rather than
  `citext`, avoiding a dependency on an extension Supabase installs outside
  `public`.
- Only `pg_trgm` is required. It is created `with schema extensions` and the
  migration sets `search_path = public, extensions`, so `gin_trgm_ops`
  resolves whether or not Supabase already enabled it. `gen_random_uuid()` is
  core in PostgreSQL 13+, so `pgcrypto` is not needed.

Two additions §5 does not list, kept and flagged rather than hidden:

- `expense_items.quantity` — nullable; specified by `backend_plan.md` §2
  (`Item.quantity`), which `db_plan.md` supplements rather than supersedes.
- `created_at` / `updated_at` on a few tables where §5 omits them. §5 is a
  design sketch (it writes "-- unchanged from db schema 2.pdf" as shorthand),
  not a DDL spec, and dropping audit timestamps would make the schema worse.

`Education` is in the `expense_category` enum: the 7-Eleven scrape has 109
real Education items (stationery, school goods), so §4's "Education has no
retail products" is out of date.

## Supabase free plan

500 MB database · 1 GB storage · 5 GB egress · 2 active projects ·
**projects pause after one week of inactivity**. This data is a few MB, so
the pause is the only limit that will ever matter — open the dashboard weekly,
and the day before any demo.


## Subcategories (migration 0008)

`products.subcategory` is populated for **1,252 of 5,186** rows (24.1%), from each retailer's own taxonomy. 7-Eleven's 3,934 rows are NULL because that scrape carries no subcategory signal — see `HANDOVER.md` §11. Regenerate the mapping with `seed/build_subcategory_seed.py`.


## Migration 0009 — assignee categories

`assignments` carries nullable `category` / `subcategory`, and
`user_expense_lines` prefers them over the payer's on a share line
(`coalesce(a.category, ei.category)`). NULL means inherit, so existing rows
were unaffected. An assignee may set their own category; name, price and date
stay the payer's. See `HANDOVER.md` §12.


## Migration 0015 — device tokens for FCM push

`device_tokens(token text PK, user_id → users on delete cascade, platform,
updated_at)`, RLS on with no policies like every other table. Additive only;
applied 23 Oct 2026, statement by statement. Keyed by the token rather than
(user, token): a token is one app install, and when another account signs in
on that phone the row must MOVE, or the old account keeps receiving its
pushes. See `docs/backend_plan.md` §6.

## Migration 0014 — only a human's English reaches the catalog

`expense_items.name_en_source` (`user` / `catalog` / `azure` / `device`).
The learning loop promotes `name_en` into `products.name_alt` only when it
is `user`. Before this it promoted machine translations nobody had
approved — "Lamb Jasmine Rice" for shelled jasmine rice — into data every
account sees and stage 1 matches on. The rows already written were
retracted by the migration.

**Apply it one `begin/commit` block at a time.** A multi-statement string is
parsed in full before any of it executes, so a batch that creates the enum
(or the column) and then uses it fails at parse time with `syntax error at
or near 'azure'`. psql is fine; a driver sending the file as one string is
not.

## Migration 0013 — user-added products need a second opinion

`products.added_by` (UID) and `products.confirmed_by` (UID[]). A `user_added`
row is served by stages 1-2 to its adder always, and to other accounts only
once `confirmed_by` has two entries — a second account confirming the same
item with the same category. Seeded rows are unaffected; the 16 rows that
predate the migration are marked confirmed. The classifier trains on trusted
rows only. Closes the hole where one account's review-screen pick became
everyone's stage-1 hit.

## Migration 0012 — English names

`expense_items.name_en` and `receipts.shop_name_en` sit beside the Thai
columns; `products.name_alt` already existed. Display only — categorization
still runs on the Thai. Filled from the catalog on a stage-1/2 match, else
from the app's on-device translation, and written back to `products.name_alt`
by the learning loop. `user_expense_lines` is dropped and recreated (a column
was added mid-list) and exposes both. One-off catalog backfill:
`scripts/backfill_translations.py`; its output is kept in
`seed/product_translations.csv` for `--apply-csv` after a reseed.

## Migrations 0010-0011 — overlap flags and keyword subcategories

`expense_items.is_duplicate_suspect` marks a line a multi-photo capture may
have doubled where the prices disagree, so the review screen can point at it
instead of asking the user to re-read the whole receipt (`HANDOVER.md` §14).

`keywords.subcategory` lets a stage-4 match name a subcategory, populated from
`seed/keyword_subcategories.json` for the 220 curated keywords only — the 2,087
google-taxonomy rows stay NULL by design (`HANDOVER.md` §15).

Together with a per-category subcategory classifier and a fix to
`merchants.type` (a slug, never a subcategory), subcategory coverage on real
scanned items went 53% -> 79%.

