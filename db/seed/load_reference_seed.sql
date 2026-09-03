-- =====================================================================
-- MyCents — load reference data (pipeline stages 1-4)
-- =====================================================================
-- Idempotent: truncates the reference tables this repo has data for, then
-- re-loads them from the CSVs produced by build_reference_seed.py.
-- Safe to re-run.
--
-- Run with psql from THIS directory so the relative \copy paths resolve:
--     psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f load_reference_seed.sql
--
-- \copy is client-side, so this works against hosted Supabase with no
-- server filesystem access. It does NOT run in the browser SQL Editor —
-- see README.md path C for that route.
--
-- Prerequisite: migrations 0001 and 0002 both applied. 0002 renames the
-- category 'Bills' -> 'Bills & Utilities'; merchants.csv is generated with
-- the new spelling, so loading it against a 0001-only database fails on
-- the enum cast for 15 rows.
--
-- Not loaded here, deliberately:
--   * brands / keywords — db_plan.md §4 names test/mycents-data/{brand_db,
--     keyword_db} as their seed sources. Those are loaded separately by
--     build_categorization_seed.py, which reads that folder directly.
--     Until then pipeline stages 3-4 are inert.
--   * shops — no such table exists. db_plan.md §5 defines none (thesis §3.5
--     describes one; the plan does not). An earlier revision of this script
--     truncated and loaded `shops`, which made it fail immediately against
--     the real schema.
-- =====================================================================

\set ON_ERROR_STOP on

begin;

-- Only the two tables this script actually has CSVs for. brands/keywords are
-- left alone so re-running this never wipes a separately-loaded stage 3-4.
truncate table products, merchants;

\echo 'loading products...'
\copy products (name, name_alt, brand, category, subcategory, price_thb, source, product_ref, url) from 'products.csv' with (format csv, header true, null '')

\echo 'loading merchants...'
\copy merchants (name_en, name_th, category, type, keywords, source) from 'merchants.csv' with (format csv, header true, null '')

-- Keep the planner honest about 5k+ rows and the trigram indexes.
analyze products;
analyze merchants;

commit;

\echo ''
\echo 'row counts:'
select 'products'  as table_name, count(*) from products
union all select 'brands',    count(*) from brands
union all select 'merchants', count(*) from merchants
union all select 'keywords',  count(*) from keywords
order by table_name;
-- Expect products 5184, merchants 47. brands/keywords 0 until
-- build_categorization_seed.py has been run.

\echo ''
\echo 'products by source:'
select source, count(*),
       count(price_thb)   as with_price,
       count(brand)       as with_brand,
       count(name_alt)    as with_english_name
from products group by source order by count(*) desc;

\echo ''
\echo 'products by category:'
select category, count(*) from products group by category order by count(*) desc;

\echo ''
\echo 'merchants by category (expect Bills & Utilities, not Bills):'
select category, count(*) from merchants group by category order by count(*) desc;
