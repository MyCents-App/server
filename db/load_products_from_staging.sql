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
-- Then derives `brands` from the loaded products (see derive_brands.sql for
-- the same logic standalone) and drops the staging table once the row count
-- checks out.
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

-- ---- derive brands from what just landed (identical to derive_brands.sql)
truncate table brands;

with b as (
  select lower(brand) as key, brand, category, source
  from products where brand is not null
),
cat as (
  select key, category,
         row_number() over (partition by key
                            order by count(*) desc, category::text asc) as rn
  from b group by key, category
),
spell as (
  select key, brand,
         row_number() over (partition by key
                            order by count(*) desc, brand asc) as rn
  from b group by key, brand
),
src as (
  select key, source,
         row_number() over (partition by key
                            order by count(*) desc, source::text asc) as rn
  from b group by key, source
)
insert into brands (name, category, subcategory, aliases, source)
select
  s.brand, c.category, null,
  coalesce((select array_agg(s2.brand order by s2.brand)
              from spell s2
             where s2.key = s.key and s2.brand <> s.brand), '{}'::text[]),
  sr.source
from spell s
join cat c  on c.key  = s.key and c.rn  = 1
join src sr on sr.key = s.key and sr.rn = 1
where s.rn = 1;

analyze brands;

-- ---- guard: refuse to finish quietly if the load came up short
do $$
declare
  n_products int;
  n_brands   int;
begin
  select count(*) into n_products from products;
  select count(*) into n_brands   from brands;
  if n_products <> 5184 then
    raise exception 'expected 5184 products, got % — staging load looks incomplete', n_products;
  end if;
  if n_brands <> 1143 then
    raise exception 'expected 1143 brands, got %', n_brands;
  end if;
  raise notice 'products=% brands=% — OK', n_products, n_brands;
end $$;

commit;

-- Staging table has served its purpose.
drop table if exists products_import;

select 'products'  as table_name, count(*) from products
union all select 'brands',    count(*) from brands
union all select 'merchants', count(*) from merchants
union all select 'shops',     count(*) from shops
union all select 'keywords',  count(*) from keywords
order by table_name;
