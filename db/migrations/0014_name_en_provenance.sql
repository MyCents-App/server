-- =====================================================================
-- MyCents — 0014: only a human's English reaches the shared catalog
-- =====================================================================
-- The learning loop wrote expense_items.name_en into products.name_alt
-- whenever the user confirmed a receipt. But name_en is usually a MACHINE
-- translation — Azure on the server, or ML Kit on the phone — and the user
-- had only ever confirmed the CATEGORY. So machine output was being
-- promoted to reference data that every other account then sees, and that
-- stage 1 matches on (lower(name_alt) = $1).
--
-- What that actually produced, on the first real Makro receipt:
--
--     ข้าวหอมมะลิแกะเม็ด   -> "Lamb Jasmine Rice"      (shelled, not sheep)
--     กระเทียมแกะกลีบใหญ่  -> "Lamb garlic cloves"
--     กะหลาบเบิ้มม่วง      -> "Purple Pumpkin"         (cabbage)
--     เบ็ดเข็มทอง          -> "gold needle hook"       (mushroom)
--
-- Nobody approved those, and they were written as though somebody had.
-- This is the same mistake 0013 fixed for categories, left open for names.
--
-- So: name_en_source records where the English came from, and the learning
-- loop promotes it to products.name_alt only when it is 'user'. A machine
-- translation still shows on the receipt it belongs to — it is display-only
-- and costs nothing to recompute — it just no longer speaks for everyone.
-- =====================================================================

-- HOW TO APPLY: statement by statement, or at least one begin/commit block
-- at a time. A multi-statement string is PARSED IN FULL before any of it
-- runs, so a batch that creates the type (or the column) and then uses it
-- fails at parse time with "syntax error at or near 'azure'" — the thing it
-- names does not exist yet. That is why this file is three blocks rather
-- than one. psql does the right thing; a driver sending the whole file as a
-- single string does not.

begin;

do $$ begin
  create type name_en_source as enum ('user', 'catalog', 'azure', 'device');
exception when duplicate_object then null;
end $$;

commit;

begin;

alter table expense_items
  add column if not exists name_en_source name_en_source;

commit;

begin;

comment on column expense_items.name_en_source is
  'Where name_en came from. Only ''user'' is promoted to products.name_alt '
  'by the learning loop (0014); ''catalog'' already came from there, and '
  '''azure''/''device'' are machine translations nobody has approved.';

-- Rows written before this migration are machine translations that were
-- promoted anyway. Mark them so, and retract the ones that reached the
-- catalog: they are Azure's guesses, not anyone's decision.
update expense_items set name_en_source = 'azure'
 where name_en is not null and name_en_source is null;

update products p set name_alt = null
  from expense_items ei
 where p.source = 'user_added'
   and lower(p.name) = lower(ei.name)
   and p.name_alt = ei.name_en
   and ei.name_en_source = 'azure';

commit;
