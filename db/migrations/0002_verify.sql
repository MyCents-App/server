-- =====================================================================
-- 0002 — pre/post checks. Safe to run any time; reads only.
-- =====================================================================
-- Run BEFORE 0002_serving_path.sql to see what the rename will touch, and
-- AFTER to confirm it landed. Every check prints its own verdict, so this
-- works in the Supabase SQL Editor as well as psql.
-- =====================================================================

\echo '--- 1. current expense_category labels ---'
select enumsortorder as ord, enumlabel as label
from pg_enum
where enumtypid = 'expense_category'::regtype
order by enumsortorder;
-- BEFORE: row 4 reads 'Bills'.  AFTER: row 4 reads 'Bills & Utilities'.
-- Note the sort order does not change: RENAME VALUE keeps the value's
-- position, so any `order by category` stays stable.

\echo '--- 2. rows carrying the renamed value ---'
select 'products'      as table_name, count(*) from products      where category::text in ('Bills','Bills & Utilities')
union all
select 'merchants',      count(*) from merchants      where category::text in ('Bills','Bills & Utilities')
union all
select 'brands',         count(*) from brands         where category::text in ('Bills','Bills & Utilities')
union all
select 'keywords',       count(*) from keywords       where category::text in ('Bills','Bills & Utilities')
union all
select 'expense_items',  count(*) from expense_items  where category::text in ('Bills','Bills & Utilities');
-- The counts are identical before and after: the rename relabels the value,
-- it does not move any row between categories.

\echo '--- 3. new receipts columns present? ---'
select column_name, data_type, numeric_precision, numeric_scale, is_nullable
from information_schema.columns
where table_schema = 'public'
  and table_name   = 'receipts'
  and column_name in ('tax_amount', 'basket_discount')
order by column_name;
-- AFTER: two rows, both numeric(12,2), both YES (nullable). BEFORE: empty.

\echo '--- 4. the check constraints came with them ---'
-- ::regclass, NOT ::regtype. Every table has a composite type of the same
-- name with a DIFFERENT oid, so `conrelid = 'receipts'::regtype` compiles,
-- runs, and silently matches nothing — it looks exactly like "the
-- constraints are missing". Cost me a detour; leaving the warning here.
select conname, pg_get_constraintdef(oid) as definition
from pg_constraint
where conrelid = 'receipts'::regclass
  and contype  = 'c'
order by conname;
-- AFTER: three rows — the pre-existing total_amount guard plus the new
-- receipts_tax_amount_check and receipts_basket_discount_check.

\echo '--- 5. reference data still intact (regression guard) ---'
select count(*) as products_total from products;
-- Expect 5184. If this moved, something other than 0002 touched the data.
