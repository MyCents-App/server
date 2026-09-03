# MyCents Database Plan — Cross-Check & Schema

Status: **implemented and live** on Supabase Postgres. This file remains the
schema's rationale; §5 below is annotated with what migrations 0002-0006
changed and why. Read `backend_plan.md` first for API surface and auth
context, and `../db/HANDOVER.md` for the operational history. This
document exists specifically to cross-check the two pre-existing ER diagrams
at the repo root (`db schema.pdf`, `db schema 2.pdf`) against (a) the app as
actually built in `App/mycents_app` and (b) the real product/merchant data
already collected in `web_fetch/`, and to produce one reconciled schema.

---

## 1. Sources cross-checked

- `db schema.pdf` (repo root) — the older/simpler ERD: `users`, `receipts`,
  `expense_items`, `rag_insights`, plus 3 reference collections (`products`,
  `brands`, `keywords`).
- `db schema 2.pdf` (repo root) — the newer/fuller ERD: adds `friendships`,
  `bill_splits`, `bill_split_members`, `bill_split_items`, `notifications`.
- `App/mycents_app/lib/models/*.dart` — what the Flutter app actually
  implements today (mocked, but the field lists are the real design intent
  since the UI was built against them).
- `web_fetch/MyCents Product Data/` — a real scrape of 1,250 products
  (Makro PRO, Big C, Watsons Thailand) + a curated `merchants.json` (Grab,
  BTS, PTT, AIS, Netflix, etc. for the service-type categories) +
  `web_fetch/7-eleven/` — a much larger 7-Eleven catalog (~39k lines full,
  a smaller sample file).
- `test/mycents-data/{product_db,brand_db,keyword_db}` — the smaller,
  hand-curated reference data the **working** categorization prototype
  (`test/backend/categorizer.py`) actually reads today.
- `server/docs/backend_plan.md` §2 — the schema proposal written before this
  cross-check, done independently from memory of the spec rather than from
  the PDFs. Turns out to agree with `db schema 2.pdf` on almost every core
  entity — a good sign neither drifted far from the actual product spec.

## 2. What the old ERDs got right

`db schema 2.pdf` already has the right entity list: `friendships`,
`bill_splits`, `bill_split_members`, `bill_split_items`, `notifications`,
alongside `users`/`receipts`/`expense_items`/`rag_insights` and the three
reference collections. Keep this as the skeleton — §5 below is a refinement
of it, not a replacement.

## 3. Gaps found vs. the app as actually built

1. **No multi-photo receipt support.** Neither ERD has a `receipt_images` (or
   equivalent) table — `receipts` has a single implicit image. The app now
   has a short/long receipt mode where a long receipt can be 2-3 photos
   (`Receipt.imageAssetPaths` is a list, ordered by capture sequence). Needs
   a `receipt_images` child table/collection (see §5).
2. **No subcategory field.** `expense_items` in both PDFs has only
   `category` (top-level). The app's `ExpenseItem.subCategory` (second-level
   tag, e.g. Food & Dining → Coffee & café) exists and is user-editable on
   the Review & Categorize screen — needs a column/field added.
3. **`bill_split_items.assigned_to` is a single value — doesn't support one
   item shared by multiple people.** The spec explicitly calls for
   "item 2 - person A & B shared." The app's `Assignment` model already
   solves this correctly: one row per (item, assignee) pair, so a shared
   item is N `Assignment` rows against the same `itemId`. **Use the
   `Assignment`-per-assignee shape, not `bill_split_items.assigned_to`.**
4. **`bill_split_members` models payment settlement
   (`amount_owed`/`amount_paid`/`settled_at`) — but the product spec is
   "visibility only, no payments."** This is a real conflict, not just a
   missing field: the old ERD assumes MyCents tracks who paid whom, which
   contradicts both `progress.md`'s stated scope and the accept/reject
   (not pay/settle) flow the app implements. **Do not carry
   `amount_owed`/`amount_paid`/`settled_at` into the real schema.** What the
   app actually needs instead is the richer status field it already has:
   `ResponseStatus {pending, accepted, rejectedOnce, insisted,
   rejectedTwice}` — visibility and acknowledgement, not money movement.
5. **`notifications` in the old ERD is too thin to render a useful detail
   view.** It has `ref_friendship_id`/`ref_split_id` only — no merchant name,
   item name, or amount, so showing a tappable notification detail would
   require extra joins back through the split/receipt. The app's
   `AppNotification` model already denormalizes this
   (`merchantName`, `itemSummary`, `amount`, `fromName`, `assignmentId`) so
   the detail view is a single read. Carry the denormalized shape into the
   real schema (§5) — a write-time cost, not a read-time one.
6. **Notification types are broader than the old ERD's generic `type`
   varchar implies.** The app's `NotificationType` enum has 8 values,
   including the reassign/insist chain (`splitRejectedOnce`, `splitInsisted`,
   `splitUnresolved`) that the old ERDs predate. Store `type` as an enum with
   this full value set, not a free-text varchar.

## 4. Reference data: three different shapes need reconciling

There are **three different field shapes** for "reference data used by the
categorization pipeline" across the repo, and they need to converge before
any of this is loaded into a real database:

| Shape | Where | Fields |
|---|---|---|
| **ERD schema** (`db schema.pdf`) | design doc only, nothing implements it | `products`: `_id, name, name_th, category, brand, source, confidence, created_at` |
| **Working prototype's actual data** | `test/mycents-data/product_db/*.json`, `brand_db/brands.json`, `keyword_db/keywords.json` — this is what `categorizer.py` reads today | products: `product_name, category, subcategory, source, added_date`; brands: `brand_name, category, subcategory, aliases[], source, added_date`; keywords: `keyword, category, confidence_weight, source, added_date` |
| **Real scraped data** | `web_fetch/MyCents Product Data/products.json` (1,250 products), `web_fetch/7-eleven/7eleven_products_full.json` (~39k lines) | `name_th, name_en, brand, category, price_thb, source, product_id, url`, (Makro rows also have `makro_leaf_category`) |

None of these three match. Concretely:

- The real scraped data has **no `subcategory` field at all** — it only has
  the 8 top-level MyCents categories (`categories.json` confirms: Food &
  Dining, Health & Wellness, Groceries, Shopping, Transport, Bills,
  Entertainment — 7 of the 8; Education has no retail products, expected).
  Subcategory tagging would need to happen either during import (mapping
  `makro_leaf_category` → a MyCents subcategory where present) or be left
  `null`/"Other" until a human/ML pass fills it in.
- The real scraped data has `name_en` **and** `name_th`, `price_thb`,
  `product_id`, `url` — richer than what the working prototype's loader
  expects (`product_name`, singular, no split by language, no price/url).
  `categorizer.py`'s matching logic keys off `product_name` — the real data
  would need a mapped `product_name` (probably `name_th`, since receipts are
  OCR'd in Thai) plus the extra fields carried along as metadata, not fed
  into the matcher.
- No `confidence` field exists on the real scraped data or the working
  prototype's product/brand files (only `keywords.json` has
  `confidence_weight`) — the ERD's blanket `confidence` column doesn't need
  to exist on the real `products`/`brands` collections; drop it. Confidence
  in the actual pipeline (`categorizer.py`) is a *pipeline-stage* concept
  (which of the 6 match steps resolved it, see `ExpenseItem.matchStep`/
  `confidence` in the Flutter model), not a property of the reference data
  itself.
- **`merchants.json`** (Grab, BTS, PTT, AIS, Netflix, etc., 51 lines) has no
  equivalent table in either ERD at all — it's the reference data for
  Transport/Bills/Entertainment (service categories with no retail SKU to
  match against). Needs its own collection, `merchants`, distinct from
  `products` (see §5).

**Recommendation:** normalize all three sources into one `products` shape
before loading into whichever store is chosen — target shape is in §5. The
`build_makro_dataset.py` / `build_bigc_dataset.py` / `build_watsons_dataset.py`
/ `build_7eleven_dataset.py` scripts already in `web_fetch/` are the ETL
source; write one more pass that maps their output fields into the target
shape (rename `name_en`→ drop or keep as `name_alt`, `name_th` → `name`,
add `subcategory: null`, drop `confidence`/`created_at` at import, keep
`price_thb` and `product_id`/`url` as optional metadata) rather than
hand-authoring more reference data in the `test/mycents-data` shape going
forward. The real scrape (1,250 + ~39k 7-Eleven rows) dwarfs the current
hand-curated set and should become the primary source once normalized.

## 5. Reconciled schema (supersedes both PDFs)

Store-agnostic — applies whichever of `backend_plan.md` §2's two storage
candidates (Mongo+Firestore vs. single Postgres) gets picked.

```
User
  id (= Firebase UID)
  email
  display_name
  avatar_url
  currency
  monthly_budget
  created_at
  updated_at

Friendship                          -- unchanged from db schema 2.pdf
  id
  requester_id
  addressee_id
  status                            -- pending | accepted | declined
  created_at
  updated_at

Receipt
  id
  user_id
  shop_name
  receipt_date
  total_amount
  currency
  ocr_engine
  status                            -- capturing | extracting | extraction_review
                                     -- | categorizing | categorization_review | confirmed
                                     -- In practice a scanned receipt is created
                                     -- directly as 'categorization_review' and
                                     -- moves to 'confirmed'; the earlier values
                                     -- are unused because the extraction draft
                                     -- lives in the app until the user confirms it.
  mode                              -- short | long          [NEW]
  tax_amount                        -- [0002] VAT lifted out of items[]. The
                                     -- engine emits tax as an item
                                     -- (engine/task.md rule 3); leaving it there
                                     -- would file tax under a spending category
                                     -- and corrupt every analytics total.
  basket_discount                   -- [0002] as printed, BEFORE the engine
                                     -- spread it across item prices. Without it
                                     -- that transform is lossy and the receipt
                                     -- no longer matches the paper.
  created_at

ReceiptImage                        -- [NEW — neither PDF has this]
  id
  receipt_id
  sequence_index                    -- capture order within the receipt
  storage_url
  ocr_raw_text                      -- per-image, not per-receipt

ExpenseItem
  id
  user_id
  receipt_id
  name
  quantity                          -- nullable; the engine emits line totals,
                                     -- not unit prices, so this is usually null
  price                             -- LINE TOTAL, matching engine/task.md rule 5
  currency
  category                          -- [0004] NULLABLE. Null means "awaiting user
                                     -- review" (pipeline stage 6). ~45% of real
                                     -- items reach that state, and a placeholder
                                     -- category would lose the distinction
                                     -- between "the pipeline chose this" and
                                     -- "nobody has chosen yet" — which is exactly
                                     -- what the review screen is built on.
                                     -- A receipt cannot be confirmed while any
                                     -- item is null.
  subcategory                       -- [NEW]
  pipeline_step                     -- [0005] now 0..6, not 1..6. 0 = shop-name
                                     -- context (receipt-level fallback).
  pipeline_confidence
  matched_on
  is_manual
  is_user_corrected
  expense_date
  created_at

RagInsight                          -- unchanged from both PDFs
  id
  user_id
  period_type
  period_start
  period_end
  insight_text
  context_json
  created_at

BillSplit                           -- renamed conceptually from bill_splits;
  id                                -- no payment fields (see §3.4)
  receipt_id
  created_by
  status                            -- draft | pending | settled
  created_at
  updated_at

Assignment                          -- REPLACES bill_split_members +
  id                                -- bill_split_items — one row per
  split_id                          -- (item, assignee) pair so a single
  item_id                           -- item can be shared by multiple people
  item_name                         -- (denormalized, avoids a join for
  merchant_name                     -- notification/detail rendering)
  assignee_user_id
  share_amount
  response_status                   -- pending | accepted | rejectedOnce
                                     -- | insisted | rejectedTwice
  responded_at
  insisted_at

Notification
  id
  user_id                           -- recipient
  type                              -- enum, 8 values incl. splitRejectedOnce/
                                     -- splitInsisted/splitUnresolved [WIDER than old ERD]
  actor_user_id                     -- who triggered it
  related_receipt_id
  related_assignment_id
  merchant_name                     -- denormalized [NEW vs. old ERD]
  item_summary                      -- denormalized [NEW vs. old ERD]
  amount                            -- denormalized [NEW vs. old ERD]
  is_read
  created_at

-- Reference / categorization data — normalized shape (see §4) --

Product
  id
  name                              -- Thai name (what OCR actually reads)
  name_alt                          -- English name, optional
  brand
  category                          -- one of the 8 fixed top-level categories
  subcategory                       -- nullable until backfilled
  price_thb                         -- optional, from real scrapes
  source                            -- makro-pro | bigc | watsons-th |
                                     -- 7-eleven-allonline | manual | user_added
  product_ref                       -- retailer's own product_id, optional
  url                               -- optional
  created_at

Brand
  id
  name
  category
  subcategory
  aliases                           -- list
  source
  created_at

Keyword
  id
  keyword
  category
  confidence_weight
  source                            -- [0003] enum widened with 'wikidata' and
                                     -- 'google-taxonomy' so the provenance of
                                     -- the seeded brand/keyword data survives
                                     -- import. Needed for triage: the 2,087
                                     -- Google-taxonomy keywords are noisy and
                                     -- must stay filterable.
  language
  created_at

-- VIEW (not a table) --

user_expense_lines                  -- [0006] THE source for history and
                                     -- analytics. Nets accepted bill-split
                                     -- shares out of whoever paid and into
                                     -- whoever accepted, so a ฿600 receipt
                                     -- shared ฿400/฿200 shows ฿200 and ฿400,
                                     -- not ฿600 and ฿400. Also applies the
                                     -- visibility rule (manual entries always
                                     -- count; scanned items only once the
                                     -- receipt is 'confirmed'; a null category
                                     -- never counts).
                                     -- Query this, never expense_items directly,
                                     -- or the two halves of the app will
                                     -- disagree about what a month cost.

Merchant                            -- [NEW — for Transport/Bills/
  id                                -- Entertainment, no retail SKU exists]
  name_en
  name_th
  category
  type                              -- e.g. ride-hailing | public-transit | utility
  keywords                          -- list
```

## 6. Storage — DECIDED: single Postgres (Supabase)

> This section's original recommendation (below) leaned toward Mongo/Firestore
> for the reference data. **That is not what was built.** Everything lives in
> one Supabase Postgres, because `pg_trgm` puts stage-2 fuzzy matching in the
> database and the split state machine benefits from real foreign keys and
> enums. §6 explicitly permitted this ("no requirement that the whole app
> share one database engine"); see `../db/HANDOVER.md` §2 for the full
> argument and the report sections it invalidates.

### Original recommendation, kept for the record

The real reference data (`Product`/`Brand`/`Keyword`/`Merchant`) is already
JSON-document-shaped straight out of the scrapers — Mongo (or Firestore) is
the natural fit regardless of what's picked for the rest. If Postgres is
chosen for `User`/`Receipt`/`Assignment`/etc. for transactional strictness on
the accept/reject state machine (see `backend_plan.md` §2 candidate B), the
reference collections can still live in Mongo/Firestore as a separate,
read-heavy store — there's no requirement that the whole app share one
database engine.

## 7. Import plan for the real scraped data

1. Write a normalization script (one per source, or one script with a
   `source` switch) that maps each of `web_fetch/MyCents Product Data/
   products.json`, `web_fetch/7-eleven/7eleven_products_full.json`, and
   `web_fetch/MyCents Product Data/merchants.json` into the §5 `Product`/
   `Merchant` shape.
2. Leave `subcategory` null on import; either backfill from
   `makro_leaf_category` where a clean mapping exists, or defer to the
   categorization pipeline's existing manual-review feedback loop
   (`categorizer.py`'s `add_product`, which already writes back to the
   product DB whenever a user manually picks a category) to fill it in over
   time.
3. Once normalized, this becomes the primary `Product`/`Merchant` seed data,
   replacing the smaller hand-curated `test/mycents-data/product_db/*.json` —
   but keep `test/mycents-data/product_db/user_added_products.json`'s role
   (the manual-feedback-writeback target) as a separate, growing source
   layered on top rather than merged in, so user corrections stay easy to
   audit separately from the bulk import.
