-- =====================================================================
-- products_import (all text)  ->  products (typed)
-- =====================================================================
-- Run this AFTER uploading server/db/seed/products.csv into the
-- `products_import` staging table via the Supabase dashboard
-- (Table Editor -> products_import -> Import data from CSV).
--
-- Why staging: the dashboard importer coerces types itself, and an empty
-- price cell or the `category` enum can make it fail opaquely. Staging as
-- text moves the casting here, where it is explicit and testable.
--
-- Drops the staging table once the row count checks out.
--
-- This does NOT populate `brands`. db_plan.md §4 names
-- test/mycents-data/brand_db/brands.json as that table's seed source, which
-- is not in this repo; deriving rows from products.brand is an extension §7
-- never asks for. `brands` and `keywords` stay empty by design.
-- =====================================================================

\set ON_ERROR_STOP on

begin;

truncate table products;

insert into products
  (name, name_alt, brand, category, subcategory, price_thb, source, product_ref, url)
select
  nullif(btrim(name), ''),
  nullif(btrim(name_alt), ''),
  nullif(btrim(brand), ''),
  btrim(category)::expense_category,
  nullif(btrim(subcategory), ''),
  nullif(btrim(price_thb), '')::numeric(12,2),
  btrim(source)::data_source,
  nullif(btrim(product_ref), ''),
  nullif(btrim(url), '')
from products_import
where nullif(btrim(name), '') is not null;

analyze products;

-- ---- guard: refuse to finish quietly if the load came up short
do $$
declare
  n_products int;
begin
  select count(*) into n_products from products;
  if n_products <> 5184 then
    raise exception 'expected 5184 products, got % — staging load looks incomplete', n_products;
  end if;
  raise notice 'products=% — OK', n_products;
end $$;

commit;

-- Staging table has served its purpose.
drop table if exists products_import;

select 'products'  as table_name, count(*) from products
union all select 'merchants', count(*) from merchants
union all select 'brands',    count(*) from brands
union all select 'keywords',  count(*) from keywords
order by table_name;
