-- =====================================================================
-- MyCents — load the stage 3-4 reference data (brands + keywords)
-- =====================================================================
-- Idempotent: truncates and re-loads `brands` and `keywords` from the CSVs
-- produced by build_categorization_seed.py. Safe to re-run.
--
-- Run with psql from THIS directory so the relative \copy paths resolve:
--     psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f load_categorization_seed.sql
--
-- Prerequisites:
--   * migration 0002 — category enum spells 'Bills & Utilities'
--   * migration 0003 — data_source has 'wikidata' and 'google-taxonomy'
--   * python3 build_categorization_seed.py   (generates the two CSVs)
--
-- This is the counterpart to load_reference_seed.sql (products + merchants,
-- stages 1-2). The two are deliberately separate: they read from different
-- source trees, and each leaves the other's tables untouched, so re-running
-- either never wipes the other's data.
--
-- Effect: pipeline stages 3 (brand lookup) and 4 (keyword match) stop being
-- inert. They have had nothing to match against since the database was
-- built — see db/HANDOVER.md §6.
-- =====================================================================

\set ON_ERROR_STOP on

begin;

truncate table brands, keywords;

\echo 'loading brands...'
\copy brands (name, category, subcategory, aliases, source) from 'brands.csv' with (format csv, header true, null '')

\echo 'loading keywords...'
\copy keywords (keyword, category, confidence_weight, source, language) from 'keywords.csv' with (format csv, header true, null '')

-- The brands trigram index and the aliases GIN index both want fresh stats.
analyze brands;
analyze keywords;

commit;

\echo ''
\echo 'row counts (expect brands 189, keywords 2313):'
select 'brands' as table_name, count(*) from brands
union all select 'keywords', count(*) from keywords
order by table_name;

\echo ''
\echo 'brands by category:'
select category, count(*) from brands group by category order by count(*) desc;

\echo ''
\echo 'keywords by source (expect google-taxonomy 2087, manual 226):'
select source, count(*) from keywords group by source order by count(*) desc;

\echo ''
\echo 'keyword match tokens live at the pipeline threshold (>= 0.70):'
select count(*) filter (where confidence_weight >= 0.70) as live,
       count(*)                                          as total
from keywords;

\echo ''
\echo 'brand match tokens (names + aliases) — what stage 3 actually searches:'
select count(*) as brand_names,
       coalesce(sum(cardinality(aliases)), 0) as alias_tokens,
       count(*) + coalesce(sum(cardinality(aliases)), 0) as total_tokens
from brands;
