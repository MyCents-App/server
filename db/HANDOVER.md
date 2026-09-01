# Database Work — Handover Notes

Author: Jackson · 2026-09-01

What I built, what I decided and why, and what's left. Written so you can pick
this up without asking me. For connecting to the database see
[`DATABASE.md`](./DATABASE.md); for the schema reference see
[`README.md`](./README.md).

---

## 1. The short version

The database exists now. It's **Supabase (hosted PostgreSQL)**, not
MongoDB + Firestore, and it's live in Singapore with the full schema applied
and the reference data going in.

- Full schema from `docs/db_plan.md` §5: 14 tables, 8 enums, 48 indexes
- `merchants` (47) and `shops` (4) loaded
- `products` (5,184) + `brands` (1,143) — one CSV upload away, see §7
- `keywords` — empty, and can't be filled from what we have (§6)
- Everything reproducible from SQL and scripts committed under `server/db/`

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

**Firebase Auth is unchanged** — still the identity provider, still Google
Sign-In, `users.id` *is* the Firebase UID. Supabase Auth is not used, so
nothing in `App/mycents_app` auth needs touching.

### Report sections this invalidates

Someone needs to update: Table 2.5 (tech stack), Table 2.8 (feasibility),
§3.4.4 (database layer), §3.5 (database design prose), Figure 3.5
(architecture diagram) and Figure 3.6 (the ERD). I have not touched the
thesis — flagging it so it isn't missed.

## 3. What's in the repo now

```
server/db/
  migrations/0001_init.sql          the whole schema
  seed/build_reference_seed.py      db-data/*.json -> normalized CSVs
  seed/*.csv                        generated: products, brands, merchants, shops
  seed/load_reference_seed.sql      CSV -> Postgres via psql \copy
  build_seed_sql.py                 CSVs -> paste-able SQL chunks (fallback)
  derive_brands.sql                 rebuilds brands from products, in-database
  load_products_from_staging.sql    staged CSV upload -> products + brands
  verify_install.sql                post-install smoke tests
  README.md                         schema reference + caveats
  DATABASE.md                       how to connect, what's inside
  HANDOVER.md                       this file
```

`db/seed_sql/` is gitignored — it's 1.75 MB of SQL derived from the CSVs.
Regenerate with `python3 build_seed_sql.py` if you want it.

**All data comes from `db-data/`.** Nothing invented, nothing pulled from
elsewhere in the project.

## 4. Schema decisions

Starting point was `db schema 2.pdf` reconciled against `docs/db_plan.md` §5.
Where they disagreed, §5 won. PDF-only fields were kept as nullable columns
rather than dropped (`bill_splits.title` / `split_method` / `due_date`,
`notifications.title` / `body`, `receipts.ocr_raw_text`).

Carried over from `db_plan.md`:

- **`assignments` replaces `bill_split_members` + `bill_split_items`.** One
  row per (item, assignee), so "item 2 — person A & B shared" is two rows
  against the same `item_id`. The old single-valued `assigned_to` couldn't
  express that.
- **No payment columns.** `amount_owed` / `amount_paid` / `settled_at` are
  gone. MyCents is visibility-only; the app tracks accept/reject, not money
  movement.
- **`receipt_images` added** for multi-photo long receipts, with
  `sequence_index` — capture order matters because extraction concatenates
  per-image OCR text in order to rejoin items split across a page break.
- **`expense_items.subcategory` added**, free text not an enum, since the
  subcategory lists live in `models/category.dart` and are still changing.
- **Notifications are denormalized** (`merchant_name`, `item_summary`,
  `amount`) so the tappable detail view is one read.
- **`products.confidence` dropped** — confidence is a pipeline-stage concept,
  not a property of reference data.

My own additions beyond §5, all defensible but worth knowing:

- `varchar` keys → `uuid`. Exception: `users.id` stays `text`, because a
  Firebase UID is a 28-character string, not a UUID.
- **`float` money → `numeric(12,2)`.** Float sums drift, and we compare item
  totals against a receipt total.
- Enum *values* match the Flutter enums verbatim (`'rejectedOnce'`, not
  `'rejected_once'`) so there's no mapping layer between Dart, FastAPI and
  Postgres.
- `rag_insights.context_json` → `jsonb` (was `text`).
- **`expense_items.quantity` added**, nullable. Extraction produces it
  (`backend_plan.md` §2 `Item.quantity`) and neither the PDF nor §5 had it.
- `notifications.related_friendship_id` kept from the PDF's
  `ref_friendship_id` — §5 dropped it, but `friendRequest` notifications
  need it.
- **`shops` table added.** Thesis §3.5 describes it (step-0 shop-name fast
  path, step-6 fallback) but it appears in neither the ERD nor §5.
- **`Education` is in the category enum.** The 7-Eleven scrape has 109 real
  Education items (stationery, school goods), so §4's "Education has no
  retail products" is out of date.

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
- All four pipeline stages return the right rows, including Thai fuzzy match.
- The staging→products→brands transform end-to-end: 5,184 in, 5,184 products
  + 1,143 brands out.
- **`derive_brands.sql` produces byte-identical output to the Python** —
  1,143 rows, zero difference in either direction. That's why `brands` needs
  no upload.

`verify_install.sql` runs most of these as a single script. Run it after the
products load and read the output.

## 6. Data caveats — please don't "fix" these silently

These are real properties of the scraped data, carried deliberately:

1. **149 Watsons products have no Thai name.** The Watsons dumps are
   English-only, so `name` falls back to `name_en`. They will never match
   Thai OCR at stage 1.
2. **121 Big C products have no price**, and `name_alt` is empty for all
   7-Eleven, Big C and Watsons rows — only Makro published both languages.
3. **141 of 1,143 brands span more than one category**, 32 with no clear
   majority (<60%). The derivation takes the most frequent, which is
   sometimes wrong: `BabyLove` resolves to *Food & Dining* when *Health &
   Wellness* is obviously right. Treat derived brands as a stage-3 starting
   point, not ground truth.
4. **50 brands existed under two spellings** differing only in case
   (`BABYLOVE` / `BabyLove`). Merged into one row, loser kept in `aliases`.
5. **18 brand names carry a trailing number** (`SUESAT 140`, `Jasmine 468`).
   Left alone — I checked, the number is *not* the price, so there's no safe
   stripping rule.
6. **`shops.default_category` is derived from catalog composition, not
   receipt behaviour.** 7-Eleven lands on *Shopping* only because the scrape
   covered the supermarket landing page (kitchenware, appliances, gift). A
   real 7-Eleven receipt is overwhelmingly *Food & Dining*. **This drives the
   step-0 fast path, so a wrong value actively misclassifies — decide before
   step 0 ships.** I left the honest derived value rather than overriding it.
7. **`shops.name_th` and `shops.aliases` are empty.** `db-data/` has no Thai
   shop names or aliases, and step 0 needs them to match Thai receipt headers.
8. **`keywords` is empty.** The curated `keyword_db` lives in
   `test/mycents-data`, which isn't in this repo. Stage 4 has nothing to match
   against until someone adds it.
9. **861 Makro rows carry `makro_leaf_category`**, not loaded. It's the raw
   material for the `subcategory` backfill in `db_plan.md` §7 step 2.

One thing I did **fix** rather than carry: text fields are now
whitespace-normalized on import. Several 7-Eleven names contained U+00A0
(non-breaking space) and five contained literal newlines. The nbsp matters —
OCR emits an ordinary space, so those products would never have matched at
stage 1, and the bug would have looked like "the pipeline just misses some
items" rather than a data problem. If you re-run the ETL, don't remove the
normalization in `clean()`.

## 7. What's left

**Immediate — the products load.** A `products_import` staging table is
already created and waiting. Two steps, in `DATABASE.md` §7.

**Then, in rough order:**

1. Decide the 7-Eleven `shops.default_category` question (§6.6).
2. Source `keywords` data, or accept that stage 4 is inert.
3. Build `RestApiRepository` against the schema — `backend_plan.md` §8's
   build order still applies, just against Postgres instead of
   Mongo + Firestore. **Set `search_path` on connect** (`DATABASE.md` §6).
4. Backfill `subcategory` — either from `makro_leaf_category`, or let
   `categorizer.py`'s existing manual-feedback loop fill it over time.
5. Update the thesis sections listed in §2.

**Housekeeping:** `db-data` currently shows every file as modified in
`git status`. It's pure CRLF — `git diff --ignore-all-space` shows zero real
changes. Don't commit it; it'd be a thousand-file diff of nothing. A
`.gitattributes` with `* text=auto eol=lf` would stop it recurring, but adding
one triggers a one-off renormalization, so do it as its own deliberate commit.
