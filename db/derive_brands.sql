-- =====================================================================
-- Derive the brands table from products, entirely in-database.
-- =====================================================================
-- Equivalent to the derive_brands() step in seed/build_reference_seed.py,
-- expressed as SQL so no data has to be shipped anywhere: brands is a pure
-- function of products.
--
-- Rules (identical to the Python):
--   * group case-insensitively — brands(lower(name)) is unique and the
--     scrapes disagree on casing ("BABYLOVE" vs "BabyLove")
--   * category  = the one the brand appears under most often; ties break on
--     category name, so the result is deterministic
--   * name      = the most frequent original spelling; ties break on spelling
--   * aliases   = the other spellings that were merged in
--   * source    = whichever source contributed the most rows for that brand
--
-- Run after products is loaded. Re-runnable.
-- =====================================================================

truncate table brands;

with b as (
  select lower(brand) as key, brand, category, source
  from products
  where brand is not null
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
  s.brand,
  c.category,
  null,
  coalesce(
    (select array_agg(s2.brand order by s2.brand)
       from spell s2
      where s2.key = s.key and s2.brand <> s.brand),
    '{}'::text[]
  ),
  sr.source
from spell s
join cat c  on c.key  = s.key and c.rn  = 1
join src sr on sr.key = s.key and sr.rn = 1
where s.rn = 1;

analyze brands;
