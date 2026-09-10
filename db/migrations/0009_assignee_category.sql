-- =====================================================================
-- MyCents — 0009: an assignee may categorise their own share
-- =====================================================================
-- Product decision: a category is a BUDGETING OPINION about one person's
-- own spending, so the two sides of a share may disagree about it.
--
--     Alice pays for a group dinner and shares a dish with Bob.
--     Alice files her portion under 'Food & Dining'.
--     Bob may file his ฿30 under 'Entertainment' — it was a night out to
--     him — without touching Alice's receipt at all.
--
-- Before this, `user_expense_lines` read `ei.category` for BOTH branches, so
-- a share inherited the payer's choice permanently and `PATCH /expenses/{id}`
-- 404'd for the assignee (the id on a share line is the ASSIGNMENT id, which
-- is not in expense_items). The assignee could see the line in their history
-- and their category totals but could never file it.
--
-- WHAT STAYS THE OWNER'S
-- ----------------------
-- Name, price and date describe the RECEIPT, not the opinion. They remain
-- editable only by whoever paid; an assignee rewriting them would silently
-- change another person's records. Only category and subcategory are
-- per-person, and they are the only two columns added here.
--
-- NULL MEANS INHERIT
-- ------------------
-- A share starts with NULL category and shows whatever the payer chose, so
-- nothing changes for existing rows and an assignee who never expresses an
-- opinion keeps tracking the payer's. The view COALESCEs; it does not copy.
-- Copying at accept-time would freeze the payer's guess, and a later
-- correction on their side would stop reaching the assignee.
-- =====================================================================

begin;

alter table assignments
  add column if not exists category    expense_category,
  add column if not exists subcategory text;

comment on column assignments.category is
  'The assignee''s own category for this share. NULL = inherit the payer''s '
  'choice from expense_items. Never set for a nobody-share: there is no one '
  'to hold an opinion.';

-- A share that belongs to nobody is nobody's spending, so there is no
-- assignee to categorise it. Guarding this in the schema rather than trusting
-- every future write, the same way assignments_nobody_is_discarded does.
alter table assignments
  drop constraint if exists assignments_nobody_has_no_category;
alter table assignments
  add constraint assignments_nobody_has_no_category
  check (assignee_user_id is not null or (category is null and subcategory is null));

-- Rebuild the view so the share branch prefers the assignee's opinion.
-- Only the two COALESCEs differ from 0006/0007; every other rule is carried
-- across unchanged.
create or replace view user_expense_lines as
  select ei.id                       as line_id,
         ei.user_id,
         ei.id                       as item_id,
         ei.receipt_id,
         ei.name,
         ei.category,
         ei.subcategory,
         ei.currency,
         ei.quantity,
         ei.price - coalesce(shared.away, 0)  as amount,
         ei.price                    as original_price,
         coalesce(ei.expense_date, ei.created_at::date) as expense_date,
         ei.created_at,
         ei.is_manual,
         ei.is_user_corrected,
         ei.pipeline_step,
         ei.pipeline_confidence,
         ei.matched_on,
         r.shop_name,
         false                       as is_share
    from expense_items ei
    left join receipts r on r.id = ei.receipt_id
    left join lateral (
      select sum(a.share_amount) as away
        from assignments a
       where a.item_id = ei.id
         and a.response_status in ('accepted', 'discarded')
         and (a.assignee_user_id is null or a.assignee_user_id <> ei.user_id)
    ) shared on true
   where (ei.receipt_id is null or r.status = 'confirmed')
     and ei.category is not null
     and (ei.price - coalesce(shared.away, 0)) > 0
  union all
  select a.id                        as line_id,
         a.assignee_user_id          as user_id,
         ei.id                       as item_id,
         ei.receipt_id,
         ei.name,
         -- The assignee's own filing, falling back to the payer's.
         coalesce(a.category, ei.category)       as category,
         coalesce(a.subcategory, ei.subcategory) as subcategory,
         ei.currency,
         null::numeric(10,3)         as quantity,
         a.share_amount              as amount,
         ei.price                    as original_price,
         coalesce(ei.expense_date, ei.created_at::date) as expense_date,
         a.created_at,
         false                       as is_manual,
         false                       as is_user_corrected,
         ei.pipeline_step,
         ei.pipeline_confidence,
         ei.matched_on,
         coalesce(a.merchant_name, r.shop_name)  as shop_name,
         true                        as is_share
    from assignments a
    join expense_items ei on ei.id = a.item_id
    left join receipts r on r.id = ei.receipt_id
   where a.response_status = 'accepted'
     and a.assignee_user_id <> ei.user_id
     and (ei.receipt_id is null or r.status = 'confirmed')
     and ei.category is not null;

commit;
