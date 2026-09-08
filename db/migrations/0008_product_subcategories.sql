-- =====================================================================
-- MyCents — 0008: backfill products.subcategory from retailer taxonomies
-- =====================================================================
-- `db_plan.md` §7 step 2 planned this and it was never run. Before this
-- migration, 5,184 of 5,186 products had a NULL subcategory (0.04% populated)
-- — the two exceptions being rows the learning loop wrote from user
-- corrections. The pipeline therefore returned a top-level category and
-- almost never a subcategory, which left the analytics drill-down with
-- nothing to break a category down by.
--
-- HOW IT IS APPLIED
-- -----------------
-- The retailer taxonomy is NOT in the database: build_reference_seed.py drops
-- it, because db_plan.md §5 gives `products` no column for it. So the mapping
-- cannot be expressed in SQL alone. `seed/build_subcategory_seed.py` rebuilds
-- it from the source JSON and writes `seed/subcategories.csv`, which this
-- migration loads through a staging table and joins on (source, product_ref).
--
-- SOURCE OF TRUTH, AND WHAT IS DELIBERATELY LEFT NULL
-- ---------------------------------------------------
-- Every value here is derived from the retailer's OWN taxonomy as scraped,
-- not guessed from the product name:
--
--   makro-pro     861 rows   makro_leaf_category, e.g. "meat/pork/chilled"
--   bigc          240 rows   bigc_category,       e.g. "snacks-and-desserts"
--   watsons-th    149 rows   watsons_category,    e.g. "vitamins-minerals"
--                -----------
--                1,250 rows  = 24% of the catalogue
--
-- **7-Eleven's 3,934 rows stay NULL.** That scrape carries a top-level
-- category and nothing else — there is no subcategory signal in the source.
-- Inferring one from the product name would be inventing data, and the whole
-- point of this table is that it is provenance-backed reference data. NULL
-- honestly means "not known", which the pipeline already handles.
--
-- A NOTE ON A MISMATCH THIS EXPOSES
-- ---------------------------------
-- Makro's groceries are filed under the `Food & Dining` category, but that
-- category's subcategory vocabulary (models/category.dart) is entirely about
-- eating out: Restaurants, Fast food, Street food, Food delivery. A carton of
-- UHT milk has no home in it.
--
-- The subcategories written below are therefore the *descriptively correct*
-- ones — 'Dairy & eggs', 'Meat & seafood', 'Fresh produce' — even where they
-- belong to the Groceries vocabulary rather than Food & Dining's. That is a
-- deliberate choice: `/analytics/by-subcategory` groups by the stored string
-- rather than validating against a fixed list, so an accurate label is more
-- useful than an empty one.
--
-- It does surface a real question for a later migration: whether these
-- products are miscategorised at the TOP level and belong in `Groceries`.
-- That is a bigger change affecting existing user data, so it is flagged
-- here rather than done quietly.
-- =====================================================================

\set ON_ERROR_STOP on

begin;

create temporary table subcategory_staging (
  source       text not null,
  product_ref  text not null,
  subcategory  text not null
) on commit drop;

-- Run psql from db/seed/ so this relative path resolves.
\copy subcategory_staging (source, product_ref, subcategory) from 'subcategories.csv' with (format csv, header true)

update products p
   set subcategory = s.subcategory
  from subcategory_staging s
 where p.source::text = s.source
   and p.product_ref  = s.product_ref
   -- Never overwrite a value the learning loop wrote from a real user
   -- correction: that is observed behaviour, this is a retailer's guess at
   -- shelf position.
   and p.subcategory is null;

commit;

\echo ''
\echo 'subcategory coverage by source (7-eleven is expected to stay 0):'
select source::text,
       count(*) filter (where subcategory is not null) as filled,
       count(*)                                        as total
  from products group by source order by total desc;

\echo ''
\echo 'subcategories now present:'
select subcategory, count(*) from products
 where subcategory is not null group by subcategory order by count(*) desc;
