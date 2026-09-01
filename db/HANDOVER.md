# Database Work — Handover Notes

Author: Jackson · 2026-09-01

What I built, what I decided and why, and what's left. Written so you can pick
this up without asking me. For connecting to the database see
[`DATABASE.md`](./DATABASE.md); for the schema reference see
[`README.md`](./README.md).

---

## 1. The short version

The database exists now. It's **Supabase (hosted PostgreSQL)**, not
MongoDB + Firestore, and it's live in Singapore.

- Full schema from `docs/db_plan.md` §5: 13 tables, 8 enums
- `products` (5,184) and `merchants` (47) loaded and verified live
- `brands` and `keywords` **empty by design** — see §6
- Everything reproducible from SQL and scripts committed under `server/db/`

**The schema follows `db_plan.md` §5 strictly.** Columns that exist only in
`db schema 2.pdf` are not carried, and there is no `shops` table. An earlier
draft included both; they were removed deliberately.

## 2. The decision that needs your attention

**We are on Postgres, not MongoDB + Firestore.**

Chapters 2 and 3 currently document a dual-database architecture. That is now
out of date. `docs/backend_plan.md` §2 always listed single Postgres as
"candidate B" — I picked it. Reasons:

1. **Fuzzy matching moves into the database.** Pipeline stage 2 is typo
   tolerance over 5,184 products. Postgres `pg_trgm` with a GIN index does
   that natively; Mongo has no real equivalent, so `categorizer.py` was
   loading JSON into Python and scanning it. Verified working: an OCR-mangled
   Thai product name (two characters corrupted) still ranks the correct
   product first at 0.804 similarity, clear of the runner-up at 0.576.
2. **Foreign keys and real enums for the split state machine.** Both
   `backend_plan.md` §5 and `db_plan.md` §3.4 worried about consistency in
   the accept/reject/insist flow. Transactions and FK constraints make that a
   non-issue.
3. **One store instead of two.** One connection, one backup, one thing to
   explain in the report.
4. Supabase supplies Storage (receipt images) and Realtime, so we don't lose
   what Firestore was there for.

Note this is a deviation from `db_plan.md` §6's own leaning, which says the
reference data is "naturally" Mongo/Firestore. §6 explicitly permits it
("no requirement that the whole app share one database engine"), and
`pg_trgm` is the reason — but it is a choice against the plan's preference,
and worth defending consciously rather than by accident.

**Firebase Auth is unchanged** — still the identity provider, still Google
Sign-In, `users.id` *is* the Firebase UID. Supabase Auth is not used, so
nothing in `App/mycents_app` auth needs touching.

### Report sections this invalidates

Someone needs to update: Table 2.5 (tech stack), Table 2.8 (feasibility),
§3.4.4 (database layer), §3.5 (database design prose), Figure 3.5
(architecture diagram) and Figure 3.6 (the ERD). I have not touched the
thesis — flagging it so it isn't missed.

Note §3.5 also describes a `shops` collection and a "step-0 shop-name fast
path". Neither exists: `db_plan.md` §5 defines no such table. Either the
thesis drops that claim, or §5 gains a table.

## 3. What's in the repo now

```
server/db/
  migrations/0001_init.sql          the whole schema
  seed/build_reference_seed.py      db-data/*.json -> normalized CSVs
  seed/products.csv                 generated, 5,184 rows
  seed/merchants.csv                generated, 47 rows
  seed/load_reference_seed.sql      CSV -> Postgres via psql \copy
  build_seed_sql.py                 CSVs -> paste-able SQL chunks (fallback)
  load_products_from_staging.sql    staged CSV upload -> products
  verify_install.sql                post-install smoke tests
  README.md                         schema reference + caveats
  DATABASE.md                       how to connect, what's inside
  HANDOVER.md                       this file
```

`db/seed_sql/` is gitignored — SQL derived from the CSVs. Regenerate with
`python3 build_seed_sql.py`.

**All data comes from `db-data/`,** and only the three files `db_plan.md` §7
names. The `*_products_sample.json` files are not read: they hold ~80 products
the named files don't, but their categories came from the superseded
keyword-guessing `categorize()` rather than each retailer's taxonomy.

## 4. Schema decisions

Implements `docs/db_plan.md` §5. Where §5 and `db schema 2.pdf` disagree, §5
wins — including where §5 simply omits a column the PDF has.

Carried from `db_plan.md`:

- **`assignments` replaces `bill_split_members` + `bill_split_items`.** One
  row per (item, assignee), so "item 2 — person A & B shared" is two rows
  against the same `item_id`. The old single-valued `assigned_to` couldn't
  express that.
- **No payment columns.** `amount_owed` / `amount_paid` / `settled_at` are
  gone. MyCents is visibility-only; the app tracks accept/reject, not money.
- **`receipt_images` added** for multi-photo long receipts, with
  `sequence_index` — capture order matters because extraction concatenates
  per-image OCR text in order to rejoin items split across a page break.
- **`expense_items.subcategory` added**, free text not an enum, since the
  subcategory lists live in `models/category.dart` and are still changing.
- **Notifications are denormalized** (`merchant_name`, `item_summary`,
  `amount`) so the tappable detail view is one read.
- **`products.confidence` dropped** — confidence is a pipeline-stage concept,
  not a property of reference data.

Not carried, because §5 does not list them (see README "Scope"):
`receipts.ocr_raw_text`; `bill_splits.title` / `total_amount` / `currency` /
`split_method` / `due_date`; `notifications.title` / `body` and any friendship
pointer; and the `shops` table.

My own type-level calls, all defensible but worth knowing:

- `varchar` keys → `uuid`. Exception: `users.id` stays `text`, because a
  Firebase UID is a 28-character string, not a UUID.
- **`float` money → `numeric(12,2)`.** Float sums drift, and we compare item
  totals against a receipt total.
- Enum *values* match the Flutter enums verbatim (`'rejectedOnce'`, not
  `'rejected_once'`) so there's no mapping layer between Dart, FastAPI and
  Postgres.
- `rag_insights.context_json` → `jsonb` (was `text`).
- **`Education` is in the category enum.** The 7-Eleven scrape has 109 real
  Education items, so §4's "Education has no retail products" is out of date.

Two additions §5 omits, kept and flagged rather than hidden:
`expense_items.quantity` (specified by `backend_plan.md` §2 `Item.quantity`),
and `created_at`/`updated_at` on a few tables where §5's sketch skips them.

### Two Supabase-specific fixes

1. **Extensions live in the `extensions` schema, not `public`.** The
   migration creates `pg_trgm` there and sets `search_path = public,
   extensions`, or the trigram index DDL fails with *"operator class
   gin_trgm_ops does not exist"*. **This affects application code too** —
   see `DATABASE.md` §6, it will cost you an hour otherwise.
2. **`users.email` is `text` + a unique index on `lower(email)`**, not
   `citext`, to avoid depending on an extension outside `public`. Same
   behaviour.

Also hardened `set_updated_at()` with a pinned `search_path` after Supabase's
linter flagged it (`function_search_path_mutable`) — a mutable search_path
lets a caller hijack the function. Verified the trigger still fires.

## 5. How I verified it

Not just "it ran". Before touching the hosted project I built a local
Postgres 16 and checked:

- Migration applies clean **twice**: on an empty database, and on one where
  `pg_trgm` was pre-installed in `extensions` (the Supabase layout).
- Enums reject invalid categories; the confidence range check rejects 1.5;
  the self-friendship check fires; `lower(email)` uniqueness catches
  `A@Example.com` vs `a@example.com`; deleting a user cascades their items.
- `updated_at` triggers fire on update.
- Trigram index is used when the planner picks it (forced with
  `enable_seqscan=off`; at 5,184 rows a seq scan is correctly cheaper).
- Stages 1 and 2 return the right rows, including Thai fuzzy match.
- The staging→products transform end-to-end: 5,184 in, 5,184 out.

Then I audited the live schema column-by-column against §5 and the ERD.
`verify_install.sql` runs most of these as a single script — run it after the
products load and read the output.

## 6. Data caveats — please don't "fix" these silently

1. **`brands` and `keywords` are empty by design.** §4 names
   `test/mycents-data/{brand_db,keyword_db}` as their seed sources, and that
   folder is not in this repo. **Pipeline stages 3 and 4 are therefore inert.**
   An earlier draft derived `brands` from `products.brand`; that was removed
   because §7 never asks for it. If you want stage 3 working, the right fix is
   to add `test/mycents-data`, not to re-derive.
2. **149 Watsons products have no Thai name.** The Watsons dumps are
   English-only, so `name` falls back to `name_en`. They will never match
   Thai OCR at stage 1.
3. **121 Big C products have no price**, and `name_alt` is empty for all
   7-Eleven, Big C and Watsons rows — only Makro published both languages.
4. **101 products have no brand**, and one carries the literal `#N/A` from a
   spreadsheet error in the scrape.
5. **18 brand values carry a trailing number** (`SUESAT 140`, `Jasmine 468`).
   Left alone — I checked, the number is *not* the price, so there's no safe
   stripping rule.
6. **861 Makro rows carry `makro_leaf_category`**, not loaded. It's the raw
   material for the `subcategory` backfill in `db_plan.md` §7 step 2.

One thing I did **fix** rather than carry: text fields are whitespace-
normalized on import. Several 7-Eleven names contained U+00A0 (non-breaking
space) and five contained literal newlines. The nbsp matters — OCR emits an
ordinary space, so those products would never have matched at stage 1, and the
bug would have looked like "the pipeline just misses some items" rather than a
data problem. If you re-run the ETL, don't remove the normalization in
`clean()`.

## 7. What's left

The reference data is in. In rough order from here:

1. **Add `test/mycents-data` to the repo** so `brands` and `keywords` can be
   seeded and stages 3–4 come alive. This is the highest-value next move —
   right now half the categorization pipeline has nothing to match against.
2. Decide whether the thesis's `shops` / step-0 fast path stays in the design.
   If it does, §5 needs a `shops` table; if not, §3.5 needs editing.
3. Build `RestApiRepository` against the schema — `backend_plan.md` §8's
   build order still applies, just against Postgres instead of
   Mongo + Firestore. **Set `search_path` on connect** (`DATABASE.md` §6).
4. Backfill `subcategory` — either from `makro_leaf_category`, or let
   `categorizer.py`'s existing manual-feedback loop fill it over time.
5. Update the thesis sections listed in §2.
