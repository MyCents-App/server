-- =====================================================================
-- MyCents — 0012: English names alongside the Thai ones
-- =====================================================================
-- The extraction model returns item and shop names in the language printed
-- on the receipt — Thai, for almost every receipt we see — and the app shows
-- them verbatim. A user who does not read Thai cannot tell what they bought.
--
-- Translation is a DISPLAY layer. It never feeds extraction (the model is
-- fine-tuned to emit the printed text) and never feeds categorization
-- (stages 1-5 match on the Thai name; a category that depended on
-- translation quality would vary by phone). So the English lives in
-- sibling columns and the Thai columns stay canonical.
--
-- WHERE THE ENGLISH COMES FROM
-- ----------------------------
--   products.name_alt      already exists (0001). 821 of 5,184 rows were
--                          filled by the scrapers; the rest are backfilled
--                          once by scripts/backfill_translations.py and
--                          recorded in seed/product_translations.csv so a
--                          reseed does not lose them.
--   expense_items.name_en  set at categorize time: the catalog's name_alt
--                          when stage 1/2 matched, else whatever the app
--                          translated on the phone (ML Kit, offline), else
--                          NULL. The user may edit it on the review screen.
--   receipts.shop_name_en  same rule for the shop name.
--
-- The learning loop (repositories/receipts.confirm) writes name_en back to
-- products.name_alt for user_added rows, and fills it on an existing row
-- whose name_alt is NULL. So each phone-side translation is paid for once
-- and then served from the catalog to everyone.
--
-- Stage 1 already matches on lower(name_alt) and the stage-5 classifier
-- already trains on it, so filling the column also helps categorize the
-- receipts that print in English (Tops, Villa, Foodland).
-- =====================================================================

begin;

alter table receipts
  add column if not exists shop_name_en text;

comment on column receipts.shop_name_en is
  'English rendering of shop_name for display. NULL when none is known. '
  'shop_name stays canonical: it is what the receipt printed and what '
  'shop_context matches on.';

alter table expense_items
  add column if not exists name_en text;

comment on column expense_items.name_en is
  'English rendering of name for display. Filled from products.name_alt on '
  'a catalog match, else from the app''s on-device translation, else NULL. '
  'name stays canonical: it is what the pipeline categorized and what the '
  'learning loop writes to products.name.';

-- Rebuild the view so both branches expose the English columns. A column
-- added mid-list cannot go through CREATE OR REPLACE, so drop and recreate
-- as 0006/0007 did (which also restores security_invoker, which 0009's
-- CREATE OR REPLACE silently reset). Every rule is carried across unchanged.
drop view if exists user_expense_lines;

create view user_expense_lines
with (security_invoker = true)
as
  select ei.id                       as line_id,
         ei.user_id,
         ei.id                       as item_id,
         ei.receipt_id,
         ei.name,
         ei.name_en,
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
         r.shop_name_en,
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
         ei.name_en,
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
         -- merchant_name is typed by the sharer, not translated; only a
         -- receipt-backed share has an English shop name.
         r.shop_name_en,
         true                        as is_share
    from assignments a
    join expense_items ei on ei.id = a.item_id
    left join receipts r on r.id = ei.receipt_id
   where a.response_status = 'accepted'
     and a.assignee_user_id <> ei.user_id
     and (ei.receipt_id is null or r.status = 'confirmed')
     and ei.category is not null;

comment on view user_expense_lines is
  'Per-user spending lines. Accepted shares are netted out of the payer and '
  'added to the assignee; discarded shares are netted out of the payer and '
  'added to NOBODY (0007). THE source for history and analytics — query this, '
  'never expense_items directly, or the two halves of the app will disagree '
  'about what a month cost. is_share marks a row the user did not pay for '
  'directly and therefore cannot edit. name_en / shop_name_en (0012) are '
  'display-only English renderings; name and shop_name stay canonical.';

commit;
