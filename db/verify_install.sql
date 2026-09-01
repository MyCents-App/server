-- =====================================================================
-- MyCents — post-install verification
-- =====================================================================
-- Run this after applying migrations/0001_init.sql and loading the seed
-- data. Works in psql and in the Supabase SQL Editor.
--
--     psql "$DATABASE_URL" -f verify_install.sql
--
-- Paste the whole output back and it confirms in one shot: extension,
-- tables, enums, indexes, row counts, and that the fuzzy-match stage
-- actually works on Thai text.
-- =====================================================================

-- Required: pg_trgm lives in the `extensions` schema on Supabase, so
-- similarity() and the % operator do not resolve without this. Any
-- application code calling them needs the same search_path (or must
-- schema-qualify as extensions.similarity(...)).
set search_path = public, extensions;

\echo '=== 1. pg_trgm present, and where ==='
select e.extname, n.nspname as schema, e.extversion
from pg_extension e
join pg_namespace n on n.oid = e.extnamespace
where e.extname = 'pg_trgm';

\echo '=== 2. tables created (expect 13; 14 while products_import still exists) ==='
select count(*) as tables_created
from information_schema.tables
where table_schema = 'public' and table_type = 'BASE TABLE';

\echo '=== 3. enum types (expect 8) ==='
select t.typname, count(e.enumlabel) as values
from pg_type t
join pg_enum e on e.enumtypid = t.oid
join pg_namespace n on n.oid = t.typnamespace
where n.nspname = 'public'
group by t.typname
order by t.typname;

\echo '=== 4. the 8 spending categories ==='
select string_agg(e.enumlabel, ' | ' order by e.enumsortorder) as categories
from pg_enum e
join pg_type t on t.oid = e.enumtypid
where t.typname = 'expense_category';

\echo '=== 5. trigram indexes (expect 2: products, brands) ==='
select count(*) as trgm_indexes
from pg_indexes
where schemaname = 'public' and indexdef like '%gin_trgm_ops%';

\echo '=== 6. RLS enabled on every table (expect rls_off = 0) ==='
select count(*) filter (where relrowsecurity) as rls_on,
       count(*) filter (where not relrowsecurity) as rls_off
from pg_class c
join pg_namespace n on n.oid = c.relnamespace
where n.nspname = 'public' and c.relkind = 'r';

\echo '=== 7. no shops table (db_plan.md §5 defines none) ==='
select coalesce(
  (select 'PRESENT — unexpected' from information_schema.tables
    where table_schema = 'public' and table_name = 'shops'),
  'absent, as expected') as shops_table;

\echo '=== 8. row counts (expect 5184 / 47 / 0 / 0) ==='
select 'products'  as table_name, count(*) from products
union all select 'merchants', count(*) from merchants
union all select 'brands',    count(*) from brands
union all select 'keywords',  count(*) from keywords
order by table_name;

\echo '     brands and keywords are empty BY DESIGN — db_plan.md §4 names'
\echo '     test/mycents-data as their seed source, which is not in this repo.'
\echo '     Pipeline stages 3 and 4 are therefore inert until it is added.'

\echo '=== 9. products by source ==='
select source, count(*),
       count(price_thb) as with_price,
       count(brand)     as with_brand,
       count(name_alt)  as with_english_name
from products group by source order by count(*) desc;

\echo '=== 10. products by category ==='
select category, count(*) from products group by category order by count(*) desc;

\echo '=== 11. subcategory left null on import (§7 step 2) ==='
select count(*) as total, count(subcategory) as with_subcategory from products;

\echo '=== 12. stage 1 smoke test: exact match ==='
select name, category, source
from products
where lower(name) = lower('มาม่า บะหมี่กึ่งสำเร็จรูป รสหมูสับ 60 ก. แพ็ค 10');

\echo '=== 13. stage 2 smoke test: fuzzy match on OCR-mangled Thai ==='
\echo '     (expect the Mama pork noodle row first, similarity ~0.80)'
set pg_trgm.similarity_threshold = 0.3;
select name, category,
       round(similarity(name, 'มาม่า บะหมี่กึ่งสำเรจรูป รสหมูสบ 60 ก. แพ็ค 10')::numeric, 3) as sim
from products
where name % 'มาม่า บะหมี่กึ่งสำเรจรูป รสหมูสบ 60 ก. แพ็ค 10'
order by sim desc
limit 3;

\echo '=== 14. merchant keyword match (feeds stages 3-4 for services) ==='
select name_en, category, type from merchants where 'grab' = any(keywords);
