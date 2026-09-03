-- =====================================================================
-- MyCents — 0005: allow pipeline_step 0 (shop-name context)
-- =====================================================================
-- Resolves the open question in db/HANDOVER.md §7 item 2: the thesis §3.5
-- describes a "step-0 shop-name fast path" that db_plan.md §5 declined to
-- define a table for. It stays — but it needs NO new table, because the
-- signal it wants is already in `brands` (158 rows with Thai aliases) and
-- `merchants` (47 curated services). A receipt's shop_name is matched
-- against the same token index stage 3 already uses.
--
-- So the thesis's `shops` collection is still not created, and §3.5 should
-- be edited to say the fast path reads brands/merchants instead.
--
-- expense_items.pipeline_step was `check (pipeline_step between 1 and 6)`.
-- Step 0 is numbered 0 because that is what the thesis calls it and because
-- it is a receipt-level signal rather than an item-level one — it deserves
-- to be distinguishable in the data from the five item-level stages.
--
-- NOTE ON ORDERING: despite the name, step 0 is applied LAST, as a fallback
-- for items that would otherwise reach stage 6 (user review). It is not run
-- first. Running it first would overwrite correct item-level matches with a
-- receipt-level guess — a Starbucks tumbler is Shopping, not Food & Dining,
-- and stage 4 already gets that right. Applied as a fallback it can only
-- ADD answers where there were none, never replace a good one. "0" names
-- the signal's scope, not its position in the sequence.
-- =====================================================================

begin;

alter table expense_items drop constraint if exists expense_items_pipeline_step_check;

alter table expense_items
  add constraint expense_items_pipeline_step_check
  check (pipeline_step is null or pipeline_step between 0 and 6);

comment on column expense_items.pipeline_step is
  'Which stage resolved this item. 0 = shop-name context (receipt-level '
  'fallback, applied after stage 4 fails); 1 exact, 2 fuzzy, 3 brand, '
  '4 keyword, 5 ML (stub), 6 user review.';

commit;
