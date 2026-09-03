-- =====================================================================
-- MyCents — 0002: align the schema with the serving path
-- =====================================================================
-- Two changes, both driven by the app <- engine <- backend flow that
-- 0001 predates. 0001 was written from db_plan.md §5 before the extraction
-- engine existed; these reconcile the schema with what it actually emits.
--
--   1. expense_category: 'Bills' -> 'Bills & Utilities'
--   2. receipts.tax_amount added
--
-- Both are safe on the live database: change 1 is catalog-only (see below)
-- and change 2 adds a nullable column. No row is rewritten by either.
-- =====================================================================

begin;

-- ---------------------------------------------------------------------
-- 1. Category enum: 'Bills' -> 'Bills & Utilities'
-- ---------------------------------------------------------------------
-- Every other layer of the system spells this category "Bills & Utilities":
--   * App/mycents_app/lib/models/category.dart      (the 8 fixed categories)
--   * App/instructions.md §5                         (the spec, "get these exactly right")
--   * test/backend/categorizer.py CATEGORIES         (the working pipeline)
--   * test/mycents-data/{brand_db,keyword_db}/*.json (the stage 3-4 seed data)
--   * web_fetch/.../merchants.json                   (the curated service merchants)
--
-- Only the Postgres enum says 'Bills'. Renaming here is strictly cheaper than
-- a mapping layer at every boundary (Dart <-> FastAPI <-> SQL), and a mapping
-- layer is exactly what db_plan.md §5's "enum values verbatim so no mapping
-- layer is needed" rule exists to avoid. This restores that intent.
--
-- ALTER TYPE ... RENAME VALUE updates pg_enum in place. The on-disk
-- representation of an enum value is its OID, not its label, so no table is
-- rewritten and no index is invalidated — it is O(1) regardless of row count.
--
-- Current exposure, per db/DATABASE.md §5 (NOT re-verified against the live
-- database — do that with the query in 0002_verify.sql before applying):
-- products holds 5,184 rows and none are 'Bills' (Food & Dining 1,775 /
-- Shopping 1,548 / Health & Wellness 1,125 / Groceries 627 / Education 109).
-- merchants holds a handful of Bills rows; they are relabelled by this
-- rename automatically, which is the point. All nine application tables are
-- still empty. None of this changes the safety of the rename — it is
-- catalog-only either way — it only bounds what the label change touches.

alter type expense_category rename value 'Bills' to 'Bills & Utilities';


-- ---------------------------------------------------------------------
-- 2. receipts.tax_amount
-- ---------------------------------------------------------------------
-- The extraction engine emits VAT as a line item named "vat"/"tax" inside
-- items[] (engine/task.md rule 3: when tax is added on top of the listed
-- prices, the model adds one extra item carrying the tax amount).
--
-- That line must NOT reach expense_items. It is not a purchase: running it
-- through the categorization pipeline would file tax under a spending
-- category and corrupt every per-category total and the analytics donut.
-- Neither is it safe to simply drop — without it the receipt no longer
-- reconciles, and the reconciliation check is the system's main defence
-- against a silently dropped item (engine/task.md §5).
--
-- So it is lifted out of items[] and stored here, on the receipt. That keeps
-- the invariant reconstructable from stored data alone:
--
--     sum(expense_items.price) + receipts.tax_amount
--         - receipts.basket_discount  ==  receipts.total_amount
--
-- basket_discount is stored for the same reason. The engine applies the
-- basket-wide discount by spreading it across item prices before returning
-- (postprocess.apply_basket_discount), so expense_items already carry
-- post-discount prices — but the pre-spread amount is what the receipt
-- actually printed, and the extraction-review screen shows it to the user.
-- Storing it keeps that display truthful after the fact and makes the
-- spreading auditable rather than a lossy one-way transform.

alter table receipts
  add column tax_amount numeric(12,2)
    check (tax_amount is null or tax_amount >= 0),
  add column basket_discount numeric(12,2)
    check (basket_discount is null or basket_discount >= 0);

comment on column receipts.tax_amount is
  'VAT/tax added on top of item prices, lifted out of the engine''s items[] '
  'so it is never categorized as a purchase. Null when VAT is already '
  'included in item prices (engine/task.md rule 3).';

comment on column receipts.basket_discount is
  'Basket-wide discount as printed, before the engine spread it across item '
  'prices. expense_items already hold post-discount prices; this is kept for '
  'display and audit (engine/task.md rule 4).';

commit;
