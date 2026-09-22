-- =====================================================================
-- MyCents — 0013: a user-added product is one person's opinion until a
--                 second person agrees
-- =====================================================================
-- The learning loop writes whatever a user confirmed on the review screen
-- — Thai name, category, subcategory and (since 0012) the English name —
-- into `products`, and every other account then gets that row as a
-- stage-1 hit. That is the mechanism that brings the review rate down,
-- and it is also a way for one account to decide, for everyone, that
-- "ชีสโรลไส้กรอก" is Education or reads as something rude in English.
--
-- Nothing in the code path was wrong; the trust model was. Shared learning
-- from untrusted accounts needs a bar, and the lowest useful one is
-- agreement: a row born from the learning loop is served
--
--   * to the account that added it, always — their correction must keep
--     working for them, or the loop teaches nothing;
--   * to everyone else, once a SECOND account has confirmed the same
--     item. Two strangers independently filing the same Thai name the
--     same way is evidence; one person is a claim.
--
-- Seeded rows (retailer scrapes, curated) carry no added_by and are
-- trusted as before. The stage-5 classifier trains only on trusted rows
-- for the same reason.
-- =====================================================================

begin;

alter table products
  add column if not exists added_by     text,
  add column if not exists confirmed_by text[] not null default '{}';

comment on column products.added_by is
  'Firebase UID of the account whose review-screen correction created this '
  'row (source = user_added). NULL for seeded rows. Not a foreign key: the '
  'catalog outlives any one account, and a deleted user''s corrections stay.';

comment on column products.confirmed_by is
  'Distinct UIDs that have confirmed this exact item, the adder included. A '
  'user_added row is served to other accounts only once this has two or '
  'more entries — see 0013 header. Always empty for seeded rows.';

-- Rows the loop created before this migration were written by the three
-- accounts that exist, all of them the developers. Treat them as confirmed
-- rather than orphaned, or the demo receipts stop matching.
update products
   set confirmed_by = array['legacy-0013', 'legacy-0013-second']
 where source = 'user_added' and cardinality(confirmed_by) = 0;

-- Stage 1/2 filter on every lookup; cheap because user_added is small.
create index if not exists products_trust_idx
  on products (source, cardinality(confirmed_by))
  where source = 'user_added';

commit;
