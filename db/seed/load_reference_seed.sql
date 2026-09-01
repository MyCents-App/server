-- =====================================================================
-- MyCents — load reference data (pipeline stages 0-4)
-- =====================================================================
-- Idempotent: truncates the four reference tables, then re-loads them from
-- the CSVs produced by build_reference_seed.py. Safe to re-run.
--
-- Run with psql from this directory so the relative \copy paths resolve:
--     psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f load_reference_seed.sql
--
-- \copy is client-side, so this works against hosted Supabase without any
-- server filesystem access.
--
-- `keywords` is intentionally not loaded — db-data/ contains no keyword data.
-- =====================================================================

\set ON_ERROR_STOP on

begin;

truncate table products, brands, merchants, shops;

\echo 'loading products...'
\copy products (name, name_alt, brand, category, subcategory, price_thb, source, product_ref, url) from 'products.csv' with (format csv, header true, null '')

\echo 'loading brands...'
\copy brands (name, category, subcategory, aliases, source) from 'brands.csv' with (format csv, header true, null '')

\echo 'loading merchants...'
\copy merchants (name_en, name_th, category, type, keywords, source) from 'merchants.csv' with (format csv, header true, null '')

\echo 'loading shops...'
\copy shops (name, name_th, aliases, default_category, source) from 'shops.csv' with (format csv, header true, null '')

-- Keep the planner honest about 5k+ rows and the new trigram indexes.
analyze products;
analyze brands;
analyze merchants;
analyze shops;

commit;

\echo ''
\echo 'row counts:'
select 'products'  as table_name, count(*) from products
union all select 'brands',    count(*) from brands
union all select 'merchants', count(*) from merchants
union all select 'shops',     count(*) from shops
union all select 'keywords',  count(*) from keywords
order by table_name;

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
