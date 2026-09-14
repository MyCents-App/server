# Database Work — Handover Notes

Author: Jackson · 2026-09-01

For what is actually *in* the tables — counts, provenance, distributions and
known gaps — see [`DATA_DESCRIPTION.md`](./DATA_DESCRIPTION.md).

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
- `brands` (**189**, was 158) and `keywords` (2,313) **now loaded too** —
  this line originally read "empty by design"; see §7.1, §8 and §9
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

1. ~~**`brands` and `keywords` are empty by design.**~~ **NO LONGER TRUE.**
   Both are loaded (158 / 2,313) and stages 3-4 are live. `test/mycents-data`
   was never missing — it sits in the capstone working tree, outside this
   repo, and `seed/build_categorization_seed.py` reads it via `--data-root`.
   The original instinct here was right, though: `brands` is seeded from the
   curated `brand_db`, **not** re-derived from `products.brand`.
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

**Items 1 and 2 below are now DONE** — see §8 for what changed since this
document was first written.

1. ~~Add `test/mycents-data` so `brands`/`keywords` can be seeded~~ **DONE.**
   158 brands and 2,313 keywords are loaded; stages 3-4 are live. The folder
   was never missing, only outside the server repo — the seed builder reads it
   from the capstone working tree via `--data-root`.
2. ~~Decide whether the thesis's `shops` / step-0 fast path stays~~
   **DONE — it stays, and it needs NO `shops` table.** The signal it wanted is
   already in `brands` (158 rows, with Thai aliases) and `merchants` (47).
   **Thesis §3.5 still needs editing** to say the fast path reads
   brands/merchants rather than a `shops` collection.
3. Build `RestApiRepository` against the API — `backend_plan.md` §3 lists the
   30 endpoints. Still outstanding; the Flutter app runs on mocks.
4. Backfill `subcategory` — either from `makro_leaf_category`, or let the
   learning loop fill it over time.
5. Update the thesis sections listed in §2. **Now also §3.5** (the `shops`
   claim) and anything describing the split accounting, which changed —
   see §8.

## 8. Changes since this document was written

Migrations `0002`-`0006`, all applied to the live project and all verified on
a throwaway Postgres 17 first.

| | |
|---|---|
| `0002` | `'Bills'` → `'Bills & Utilities'`, matching every other layer. Catalog-only rename, no rows rewritten. Adds `receipts.tax_amount` and `basket_discount`. |
| `0003` | `data_source` += `wikidata`, `google-taxonomy` — keeps the provenance of the brand/keyword seed, which matters because the Google-taxonomy keywords are noisy and must stay filterable. |
| `0004` | `expense_items.category` nullable. Null = awaiting user review; ~45% of real items land there, and a placeholder would destroy the distinction the review screen depends on. |
| `0005` | `pipeline_step` widened to 0..6 for the shop-context step. |
| `0006` | `user_expense_lines` view — nets accepted bill-split shares out of the payer and into the assignee. |

**A repo-reproducibility bug was fixed along the way.** `merchants.csv` held 15
rows spelled `'Bills'`, so after `0002` a rebuild from scratch would fail on
the enum cast. `build_reference_seed.py` now normalizes on import. Separately,
`seed/load_reference_seed.sql` was already broken before any of this work — it
truncated a `shops` table that does not exist and loaded a `brands.csv` that
the builder never generates, so it would have failed on its first statement.
Both are fixed.

**Two data corrections**, recorded in `seed/keywords_gap_fill.json`:
`detergent` and `tissue` were filed under Food & Dining despite being
non-edible household goods — on a real receipt, laundry detergent counted as
dining. Their Thai equivalents were already filed correctly.

**Please don't "fix" these either:** the 48 gap-fill keywords come from the
project's own written spec (`MyCents_Data_Collection_Guide.md` §1.3), of which
69 of 137 had never been entered. Ambiguous words were deliberately left out
with reasons in the file — notably `ticket`, which the guide lists under both
Transport and Entertainment, so a bare match would silently favour whichever
weight was higher.

---

## 9. Thai chains added to `brands` — 2026-09-03

`brands` went **158 → 189**. The problem was that Thai chains people actually
buy from — Kamu Kamu, MIXUE, Suki Teenoi — were not in the table at all, so
step 0 could not fire and every line on those receipts fell through to keyword
matching or user review.

**31 chains added**, all `source='manual'`, each with English, uppercase-POS
and Thai aliases: 8 bubble-tea/cafe chains (MIXUE, Kamu Kamu, KOI The,
Bearhouse, Fire Tiger, Punthai, Class Cafe, Dakasi), 12 suki/hotpot/sit-down
(Suki Teenoi, Mo-Mo-Paradise, Sukishi, Shabu Indy, Hachiban, Ootoya, Katsuya,
Zen, Sizzler, Santa Fe, Coca Suki, Laem Charoen), 5 fast food (Texas Chicken,
Popeyes, Dairy Queen, Auntie Anne's, A&W) and 6 bakery/dessert (Swensen's,
Dunkin', Krispy Kreme, Baskin-Robbins, Puff & Pie, Daddy Dough).

**14 existing rows had their subcategory corrected.** This is the part worth
knowing about. The wikidata-sourced rows were filed under generic `Retail` or
`Food & Beverage`, and *neither is in* `SINGLE_CATEGORY_SUBCATEGORIES` — so
Bar-B-Q Plaza, Din Tai Fung, The Pizza Company, Chester's, Black Canyon,
ChaTraMue, Mikucha, Ochaya, Tiger Sugar, D'Oro and กรีนบีนส์ were present in
the table and contributed exactly as much as an unknown merchant. They are now
`Food & Dining` with a real subcategory. Only unambiguous single-category
eateries were touched: `tops market`, `tops food hall`, `jiffy`, `108 shop`
and `virgin active` were deliberately left generic.

Net effect: brands that can drive step 0 went **38 → 83**; match tokens
(names + aliases) went **419 → 541**.

**Measured, and it is a small number on this corpus — say so in the report.**
An A/B over the 237 distinct gold item names (same pipeline, brand set
reconstructed in memory for the "before" arm) moved auto-categorization
**54.9% → 55.3%: exactly one item**, `'น้ำมะนาวแช่เย็น Fresh Lemonade'` on a
MIXUE receipt, 6 → 0.

That is not the change under-delivering, it is the corpus not measuring it:

- 60 of the receipts are 7-Eleven, where step 0 *correctly* declines.
- Step 0 already fired 21 times before this work, via the trade-word patterns
  in `SHOP_TYPE_PATTERNS` — `ร้านอาหารสุกี้ตี๋น้อย` matched on `ร้านอาหาร`
  long before Suki Teenoi was a brand row. The brand row makes it robust
  (`ตี๋น้อย สาขาบางมด` has no trade word) rather than newly-possible.
- The measurement dedupes by **distinct item name**, so 16 MIXUE receipts
  collapse to a handful of drink names, most of which stage 4 already caught
  on words like ชา and นม.

The gain this change actually buys is **per receipt from a chain the corpus
barely contains** — and it is a floor, not a lift: it stops a Kamu Kamu or
Sizzler receipt from arriving at the review screen with every line blank.
Worth re-measuring after task B, on receipts scanned from these chains.

**Aliases were chosen against the matcher, not for completeness.** Latin
tokens get word-boundary checks, but a **Thai token is a plain substring
match** (`matcher.contains_token`), so a short Thai alias inside a common
product name would misfile it. `ชา` (tea) is exactly the alias not to add.
Bare `zen`, `dq`, `koi` and `coca` were left out for the Latin equivalent of
the same reason — `coca` would have collided with Coca-Cola.

**Verification.** `tests/test_brand_seed.py` (new, 56 cases) asserts against
the generated `seed/brands.csv`: every listed chain resolves to an allowlisted
subcategory, no mixed basket has drifted *into* the allowlist, and brand-token
collisions are limited to the three audited in `KNOWN_TOKEN_COLLISIONS`
(`tops market`, `fuji`, `chatramue` — all benign, reasons in the file). The
whole set was also run through the real `shop_context.resolve()` against the
rebuilt CSV: 56 shop names resolve, 12 mixed baskets still decline.

**Loaded with asyncpg, not psql.** There is no `psql` on the dev Mac. The
effect is identical to `seed/load_categorization_seed.sql` — truncate
`brands` + `keywords`, `copy` both CSVs, `analyze`, one transaction. That SQL
script remains the reference procedure; its expected-count `\echo` lines were
stale (`brands 158, keywords 2265`, and `manual 178`) and now read 189 / 2313
/ 226.


---

## 10. Migration 0007 — shares that belong to nobody · 3 Sep 2026

Applied live and verified: `response_status` has 6 values, `assignee_user_id`
is nullable, both new objects exist, the view rebuilt.

**What it adds.** A `discarded` state, and a nullable `assignee_user_id` so a
share can belong to nobody. `user_expense_lines` nets discarded shares out of
the payer and adds them to **no one**.

**Why.** Every satang used to end up in somebody's history — accepted shares
moved to the assignee (`0006`), everything else stayed with the payer,
`rejectedTwice` included. That fails in two ordinary cases: the assignee
rejects and the payer is sure it is not theirs either, or the other person does
not use MyCents at all. In both, the payer's only escape was deleting the whole
line, which throws away the part of the item that genuinely IS theirs.

**The accounting cost, stated plainly.** Discarding **breaks conservation**:
pay ฿30, discard ฿20, and MyCents records ฿10 across all users while ฿30 left
the wallet. `0006` was deliberately conservative, so this is a departure, not
an oversight. It follows the rule `0006` set — "an expense is what a person
SPENT, not what their card was charged" — and the receipt is still shown in
full, because `GET /receipts` reads `expense_items` and never this view.

**Three details that are easy to get wrong:**

1. **`NULL <> ei.user_id` is NULL, not true.** Rule 2 of the view (ignore a
   share the payer assigned to themselves) had to be rewritten as
   `(a.assignee_user_id is null or a.assignee_user_id <> ei.user_id)`, or every
   nobody-share is silently skipped and the whole feature does nothing.
2. **A NULL assignee makes the unique constraint toothless.** Postgres treats
   NULLs as distinct, so `(split, item, NULL)` could repeat without limit and
   each copy would subtract again. Hence the partial index
   `assignments_unique_nobody_share`.
3. **`assignments_nobody_is_discarded`** enforces that an unassigned row is
   always `discarded`. This is a real guard, not decoration — it caught a bug
   the same day, where an amount edit set `'pending'` first and corrected
   nobody-shares in a second statement. The status must be chosen inside the
   UPDATE.

**Two transactions.** A new enum value cannot be used in the transaction that
adds it, so the file commits between them. `psql -f` handles this naturally;
anything that wraps the whole file in one transaction will fail.

**Applied without psql.** There is none on the dev Mac. The asyncpg script
splits the file on the `commit;` / `begin;` boundary and sends each half
separately — the same approach used for the categorization seed in §9.

---

## 11. Stage 5 and migration 0008 — 7 Sep 2026

### Migration `0008` — `products.subcategory` backfilled

`db_plan.md` §7 step 2, finally done. **0.04% → 24.1%** (2 → 1,252 of 5,186).

Every value comes from the retailer's own taxonomy as scraped, never guessed
from a product name:

| source | filled | from |
|---|---|---|
| makro-pro | 861/861 | `makro_leaf_category`, 44 leaf paths |
| bigc | 240/240 | `bigc_category`, 7 aisles |
| watsons-th | 149/149 | `watsons_category`, 3 aisles |
| 7-eleven | **0**/3,934 | **no signal in the source** |

**7-Eleven stays NULL and that is not laziness.** Its scrape carries a
top-level category and nothing else; the product URLs are flat slugs with no
aisle path (checked). Inferring a subcategory from the name would be inventing
reference data. NULL means "not known", which the pipeline already handles.

**The taxonomy is not in the database**, so this could not be done in SQL
alone — `build_reference_seed.py` drops those fields because §5 gives
`products` no column for them. `seed/build_subcategory_seed.py` rebuilds the
mapping from the source JSON and writes `seed/subcategories.csv`; the
migration loads it through a staging table and joins on
`(source, product_ref)`. All 1,250 join cleanly.

**Two departures from `models/category.dart`, both deliberate:**

- `Pet supplies` is not in the app's vocabulary. The 40 rows are cat and dog
  food; calling them `Gifts` to fit would be less true than adding a word.
- Makro groceries are categorised **Food & Dining**, whose subcategory list is
  about eating out (Restaurants, Fast food, Street food). A carton of UHT milk
  has no home there, so the descriptive value is used (`Dairy & eggs`,
  `Meat & seafood`) even though it belongs to the Groceries vocabulary.
  `/analytics/by-subcategory` groups on the stored string rather than
  validating against a list, so an accurate label beats an empty one.

> **Open question this exposed.** Those Makro products may be miscategorised at
> the TOP level and belong in `Groceries`. That change would touch existing
> user data, so it is flagged rather than done quietly.

**Practical effect today is nil**, and the report should say so: the two
stage-2 hits on a real 20-receipt test are both 7-Eleven items, which are
still NULL. The shops people actually scan are the ones still missing.

### Stage 5 is no longer a stub

`app/services/categorization/classifier.py` — character n-gram multinomial
Naive Bayes, pure Python, no new dependency. **The training data was already
in this database**: `products` and `keywords` both carry a category, 8,315
labelled rows. That is what unblocked it; the "no labelled data" reason in
`SESSION_PROGRESS.md` overlooked the catalogue itself.

Trained at startup from Postgres (0.33 s, 0.03 ms per prediction) rather than
shipped as a pickle, so it cannot drift from the tables stages 1-4 match
against, and the learning loop's new rows are picked up on the next restart.

| | stages 1-4 | with stage 5 |
|---|---|---|
| coverage, 20 real receipts | 50.0% | **61.8%** |
| coverage, 84-receipt gold corpus | 55.3% | **68.4%** |
| precision of answers given | 94.1% | **95.2%** |

Three things were needed, each measured rather than guessed:

1. **Truncated training copies.** Catalogue names average 47.4 characters, a
   till prints ~19. Training on full titles alone taught e-commerce prose.
2. **Small classes dropped** (`MIN_CLASS_ROWS = 300`). With all 8 categories
   in play it confidently returned `Bills & Utilities` for a sandwich.
3. **A 0.90 confidence floor.** From a threshold sweep: 0.90 held precision at
   100%, 0.80 fell to 75%, 0.70 to 64%, and answering everything gave 100%
   coverage at 41% precision. A wrong category is silent; a declined one costs
   a tap.

---

## 12. Migration 0009 — an assignee categorises their own share · 10 Sep 2026

Applied live and verified: `assignments` has `category` / `subcategory`, the
constraint exists, and the view rebuilt.

**What it adds.** Nullable `category` and `subcategory` on `assignments`, and
a `user_expense_lines` share branch that reads
`coalesce(a.category, ei.category)`.

**Why.** A category is a *budgeting opinion about one person's own money*, and
the two sides of a share are allowed to disagree — Alice files a group dinner
under Food & Dining while Bob files his ฿30 under Entertainment. Before this
the share branch read `ei.category` for both, so an assignee saw the payer's
choice in their own history and their own category totals, permanently.

**It also fixed a 404 that looked like a bug.** The id on a share line is the
ASSIGNMENT id (`a.id as line_id`), not an `expense_items` id, so
`PATCH /expenses/{id}` could never match and returned "Expense not found" for
a row the user could plainly see. It now routes an assignment id to the
assignee's own columns, and refuses name/price/date with a **422** — those
describe the payer's receipt, and an assignee rewriting them would silently
change another person's records.

**NULL means inherit, not copy.** A share starts NULL and shows whatever the
payer chose, so nothing changed for existing rows and a later correction on
the payer's side still reaches an assignee who never expressed an opinion.
Copying at accept-time would freeze the payer's first guess forever.

`assignments_nobody_has_no_category` keeps both columns NULL on a nobody-share:
there is no one there to hold an opinion.

---

## 13. Page-overlap de-duplication — 10 Sep 2026 (no schema change)

`app/services/page_overlap.py`, applied at `POST /receipts/categorize`.

A long receipt shot as two overlapping photos came back with six items
extracted twice, summing ฿47.50 over its printed total. The engine's stitcher
matches repeated **lines** before calling the model, and it found no seam
because the two OCR passes read the shared region completely differently —
one collapsed it into a run-on line of digit noise, the other produced
different noise. Line matching had nothing to work with.

The rule that replaced it works on the extracted ITEMS:

1. **Only multi-page captures.** `ocr_texts` has one entry per photo; a
   single-photo receipt has no seam and is never examined. This is what keeps
   a shopper who buys two of the same thing safe.
2. **Position.** Photos run top to bottom, so a duplicate can only be the tail
   of one page reappearing as the head of the next: one contiguous run,
   starting at the first repeated line, ending at the first line that is not a
   repeat. At least two lines — one repeat alone cannot be told apart from
   buying something twice.
3. **Price, then name.** Prices must match to the satang; names are then
   compared with a similarity ratio (stdlib `difflib`, 0.85). A price is a
   number the OCR either read or did not; a name it can garble a dozen ways.

**The printed total is reported, not required.** An earlier version refused to
delete unless the remainder reconciled exactly. That was wrong: the same
capture that duplicates lines also mis-reads prices and drops them, so a
receipt with one bad price would keep its duplicates too. The real receipt
still does not reconcile after de-duplication — it read `ผักกวางตุ้ง` at ฿109
on one page and ฿25 on the other, and lost a ฿17.00 line — and that is the
review screen's job, not this pass's.

`tests/test_page_overlap.py` — 16 cases, including the real receipt.

---

## 14. Migration 0010 — flagging lines a capture may have doubled · 10 Sep 2026

`expense_items.is_duplicate_suspect`, false on every existing row.

The overlap pass (§13) deletes only what the seam PROVES: same price to the
satang, near-identical name, contiguous at the page boundary. The case it
cannot prove turned out to be the common one. On a real CP Axtra capture the
first photo ended on `กะหล่ำปลี แพ็คละ` with the price printed on the next
line, below the frame — so the model reused ฿95.00 from the egg tray above it
while the second photo read the true ฿17.00. One cabbage, two lines, two
prices, and no price comparison can match them.

Guessing which price is right would be inventing data and deleting the wrong
copy cannot be undone, so both are kept and flagged. The review screen leads
with an amber card naming them and puts a `possible duplicate` badge on the
rows, so the user checks two lines instead of re-reading twenty-three.

Detection was extended to match this: a price disagreement no longer ENDS the
seam scan (which is why the cabbage escaped the first version) — it continues
the run and marks the pair. Both halves are flagged, because marking only the
second copy leaves the user comparing a flagged line against an unflagged one.

---

## 15. Migration 0011 and subcategories end to end · 14 Sep 2026

Subcategory coverage on real scanned items went **53% → 79%**, in three
independent steps. Measured like-for-like over the same 34 stored items: 18
had one, 27 would now.

### `keywords.subcategory` (migration 0011)

Stage 4 is the pipeline's biggest contributor (~39% of gold items) and was the
only matching stage that could not name a subcategory, because the table had
no column for one — measured at 1 of 13 keyword-matched items.

Populated from `seed/keyword_subcategories.json` for the **220 hand-curated**
keywords. The 2,087 google-taxonomy rows stay NULL: noisy, rarely fire, and
assigning each a subcategory would be inventing reference data.

Eight curated keywords are NULL on purpose, reasons in the file's `_skipped`
block. Two are worth knowing because they were found by testing, not by
reading: **`นม` (milk) and `ไข่` (egg)**. `ชานมไข่มุก` — bubble milk tea — was
being filed as `Dairy & eggs`, because `ไข่มุก` means "pearl" and `นม` sits
inside any milk-tea name. Left NULL, the subcategory model judges from the
whole name instead of a two-character substring.

Food & Dining ingredient keywords use descriptive values from the GROCERIES
vocabulary (`Meat & seafood`, `Dairy & eggs`), exactly as `0008` did for
products: the app's Food & Dining list is about eating out, and a pack of pork
belongs to neither `Restaurants` nor `Other`.

### A subcategory model, and the floor that broke it

`classifier.py` now trains one subcategory model per category — the right
framing, since the category is already decided when it is asked. It runs as a
FALLBACK only, never over a subcategory a lookup supplied: a row in `products`
or `brands` is a recorded fact, this is an inference.

The first attempt scored **29.5% precision** and looked hopeless. The cause was
`MIN_CLASS_ROWS = 300` — no subcategory in the catalogue reaches 300 rows (the
largest, `Drinks & beverages`, has 236), so every model collapsed to one class.
With its own floor of 30 it scores **96.3%** on held-out catalogue rows at a
0.99 confidence gate:

| MIN_CLASS_ROWS | coverage | precision |
|---|---|---|
| 300 | 56% | 29.5% |
| 100 | 74% | 95.0% |
| 30 | 82% | 96.3% |
| 10 | 83% | 97.2% |

**That 96% is optimistic and the report should say so.** It is measured on
catalogue-shaped text, the same distribution as training. Spot-checking the 10
subcategories it invented on real receipts: 7 clearly right, 1 arguable, 2
wrong — and both wrong ones trace to stage-4 keyword substring matches, not to
the model (see §16).

The biggest gap it fills is 7-Eleven: 3,934 of 5,190 products have no
subcategory, so stages 1-2 could match the most-scanned shop exactly and still
return nothing for the second level.

### `merchants.type` was being stored as a subcategory

A pre-existing bug found while testing the above. `type` is a descriptive slug
— `electricity`, `ride-hailing`, `streaming-video` — and it was passed straight
through, so values outside the app's vocabulary reached `expense_items`.
`/analytics/by-subcategory` groups on the stored string, so `electricity` and
`Electricity` were two slices of one thing.

There is now a 21-entry mapping in `reference.py`. `airline` and `loan` stay
unmapped because no matching subcategory exists, and an unmapped type yields
NULL rather than a guess.

A side effect worth knowing: stage 0 is gated on `subcategory` being in
`SINGLE_CATEGORY_SUBCATEGORIES`, so **merchants could never drive stage 0
before this**. A photographed electricity bill can now file a whole receipt.

---

## 16. Brand matching against POS names · 14 Sep 2026

A Watsons receipt arrived with every line uncategorized: `NiveaBodysePdrn3`,
`NiveaVitCExBright50`, `ColgateTP Optic Health`.

`Nivea` IS in `brands`. Stage 3 could not see it, because the Latin branch of
`contains_token` requires alphanumeric boundaries on both sides — the rule that
stops `ais` matching inside `raisin`. A till welds the brand to the next word,
so the boundary never appears.

`contains_brand_token` relaxes it for BRANDS only. A keyword is an ordinary
word (`egg`, `milk` turn up inside other words constantly); a brand is a
distinctive made-up string.

Measured across all 5,190 catalogue names, a bare prefix rule produced 8 new
matches of which **2 were wrong, both the same shape**: `major`
(Major Cineplex) inside `majorette`, a toy-car brand. A length floor cannot
separate those — `majorette` is longer than `nivea`.

**Case does.** `NiveaBodyse` and `ColgateTP` change case exactly where the word
ends, because that is how a POS name is assembled; `majorette` is one ordinary
word. A prefix match therefore also requires a lower-to-upper transition (or
letter-to-digit, for `Nivea50`) read from the RAW name before lowercasing.

| corpus | without | with |
|---|---|---|
| gold, 237 Thai names | 68.4% | 68.4% — no change, no regression |
| real scanned items, 42 | 79% | 79% |
| unseen Watsons-style names, 8 | 1/8 | **5/8** |

The first two are flat because both corpora are Thai receipts; this failure
mode needs English CamelCase POS names, which they barely contain.

**A data gap, not a logic one, remains:** `GarnierMenTurboBright` still fails
because **Garnier is not in `brands` at all**. Nor are Dove, Pantene,
Sensodyne, Vaseline or Listerine. Adding a handful of drugstore brands would do
more for Watsons receipts than further matcher work.

**Note on measuring this honestly.** The 42-item figure cannot show the gain:
the user had already corrected that Watsons receipt by hand, and the learning
loop wrote all four names into `products` as `user_added`, so stage 1 resolves
them before stage 3 is reached. Any future measurement of a matcher change has
to exclude `source='user_added'` rows or it measures the corrections instead.

