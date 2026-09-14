-- =====================================================================
-- MyCents — 0011: a stage-4 keyword match can return a subcategory
-- =====================================================================
-- Stage 4 (keyword match) is the pipeline's biggest single contributor —
-- roughly 39% of real gold items — and it was the only matching stage that
-- could not name a subcategory, because `keywords` had no column for one.
-- Stages 0-3 all carry one (from `brands` or `products`), so a receipt came
-- back with subcategories on the lines those stages happened to resolve and
-- nothing on the rest: measured at 1 of 13 keyword-matched items.
--
-- The column is populated from `seed/keyword_subcategories.json` for the 226
-- HAND-CURATED keywords only. The 2,087 google-taxonomy rows stay NULL
-- deliberately: they are noisy, they rarely fire, and assigning a subcategory
-- to each would be inventing reference data rather than recording it.
--
-- Five curated keywords are also left NULL on purpose, with reasons in the
-- seed file's `_skipped` block — `อาหาร` ("food") and `ข้าว` ("rice") are the
-- clearest: one matches any dish at all, and the other cannot distinguish the
-- grain from a rice dish.
--
-- Stage 5 (the classifier) still returns no subcategory. It predicts the top
-- level only, and the labelled data for a second-level model barely exists:
-- `products.subcategory` is filled for 24% of rows and 0% of 7-Eleven, which
-- is both 76% of the catalogue and the shop most often scanned.
-- =====================================================================

begin;

alter table keywords
  add column if not exists subcategory text;

comment on column keywords.subcategory is
  'Second-level label returned by a stage-4 match. NULL means none is known: '
  'all google-taxonomy rows, plus curated keywords too generic to place '
  '(see db/seed/keyword_subcategories.json). Free text, matching '
  'expense_items.subcategory — the subcategory lists live in the Flutter '
  'app''s models/category.dart and are still changing.';

commit;
