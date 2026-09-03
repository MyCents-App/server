-- =====================================================================
-- MyCents — 0007: shares that belong to nobody
-- =====================================================================
-- THE HOLE THIS CLOSES
-- --------------------
-- Until now every satang of an item ended up in SOMEBODY's history. Accepted
-- shares moved to the assignee (0006); everything else stayed with the payer,
-- `rejectedTwice` included, on the reasoning that "they really did pay, and
-- nobody acknowledged it".
--
-- That reasoning fails in two ordinary situations:
--
--   1. The assignee rejects, the payer is sure it is not theirs either. The
--      payer is now forced to carry a ฿20 share of a ฿30 item that they know
--      they did not consume. Their only escape is deleting the whole ฿30
--      line, which throws away the ฿10 that genuinely IS theirs.
--
--   2. The other person does not use MyCents at all. An assignment is a
--      foreign key to `users`, so there was nobody to assign to and no way to
--      express the split. Same forced choice: carry it, or delete the line.
--
-- A DISCARDED share is the third answer: an amount the payer has declared is
-- not their own consumption, which no one has accepted. It comes off the
-- payer's total and lands in nobody's.
--
-- WHAT THIS COSTS, STATED PLAINLY
-- -------------------------------
-- Discarding breaks conservation. Alice pays ฿30, discards ฿20: across every
-- user MyCents now records ฿10, but ฿30 left her wallet. 0006 was careful to
-- conserve, so this is a deliberate departure and not an oversight.
--
-- It is consistent with the rule 0006 already established — "an expense is
-- what a person SPENT, not what their card was charged". A discard is the
-- payer asserting the amount was not their spending. MyCents tracks personal
-- consumption for budgeting, not cash flow; there is no ledger to balance.
-- The receipt itself is still shown in full, exactly as printed, because
-- `GET /receipts` reads expense_items and never this view.
-- =====================================================================

\set ON_ERROR_STOP on

begin;

-- 1. The new terminal state. -----------------------------------------------
alter type response_status add value if not exists 'discarded';

commit;
-- A new enum value cannot be used in the same transaction that adds it.
begin;

-- 2. An assignment may now point at nobody. --------------------------------
-- Case 2 above: the other person has no MyCents account, so there is no
-- users row to reference. The share still needs to exist as a row, because it
-- carries the amount that must come off the payer.
alter table assignments alter column assignee_user_id drop not null;

comment on column assignments.assignee_user_id is
  'The person this share was given to. NULL means nobody — either the other '
  'party does not use MyCents, or the payer discarded the share after a '
  'rejection. A NULL row is always response_status = ''discarded''.';

-- A NULL assignee makes the existing unique constraint toothless: Postgres
-- treats NULLs as distinct, so (split, item, NULL) could repeat without
-- limit and each copy would subtract again from the payer. One nobody-share
-- per item per split.
create unique index if not exists assignments_unique_nobody_share
  on assignments (split_id, item_id)
  where assignee_user_id is null;

-- Only a discarded share may be unassigned; every other state describes
-- something a real person is expected to answer.
alter table assignments add constraint assignments_nobody_is_discarded
  check (assignee_user_id is not null or response_status = 'discarded');

-- 3. Teach the spending view about discards. -------------------------------
-- A discarded share leaves the payer exactly like an accepted one does. The
-- difference is the other half: an accepted share reappears as the assignee's
-- line, a discarded share reappears nowhere.
drop view if exists user_expense_lines;

create view user_expense_lines
with (security_invoker = true)
as
-- (a) What the payer is left with after accepted AND discarded shares.
select
    ei.id                                   as line_id,
    ei.user_id,
    ei.id                                   as item_id,
    ei.receipt_id,
    ei.name,
    ei.category,
    ei.subcategory,
    ei.currency,
    ei.quantity,
    ei.price - coalesce(shared.away, 0)     as amount,
    ei.price                                as original_price,
    coalesce(ei.expense_date, ei.created_at::date) as expense_date,
    ei.created_at,
    ei.is_manual,
    ei.is_user_corrected,
    ei.pipeline_step,
    ei.pipeline_confidence,
    ei.matched_on,
    r.shop_name,
    false                                   as is_share
  from expense_items ei
  left join receipts r on r.id = ei.receipt_id
  left join lateral (
      select sum(a.share_amount) as away
        from assignments a
       where a.item_id = ei.id
         and a.response_status in ('accepted', 'discarded')
         -- Rule 2 (0006): a share the payer assigned to themselves is
         -- bookkeeping, not a transfer. Written with an explicit NULL check
         -- because `NULL <> ei.user_id` is NULL, not true — without this a
         -- discarded nobody-share would be silently skipped and the whole
         -- feature would do nothing.
         and (a.assignee_user_id is null or a.assignee_user_id <> ei.user_id)
  ) shared on true
 where (ei.receipt_id is null or r.status = 'confirmed')
   and ei.category is not null
   and ei.price - coalesce(shared.away, 0) > 0

union all

-- (b) Shares this user accepted from somebody else's receipt.
-- Unchanged: 'discarded' is deliberately absent, which is the entire point —
-- the amount lands in nobody's history.
select
    a.id                                    as line_id,
    a.assignee_user_id                      as user_id,
    ei.id                                   as item_id,
    ei.receipt_id,
    ei.name,
    ei.category,
    ei.subcategory,
    ei.currency,
    null::numeric(10,3)                     as quantity,
    a.share_amount                          as amount,
    ei.price                                as original_price,
    coalesce(ei.expense_date, ei.created_at::date) as expense_date,
    a.created_at,
    false                                   as is_manual,
    false                                   as is_user_corrected,
    ei.pipeline_step,
    ei.pipeline_confidence,
    ei.matched_on,
    coalesce(a.merchant_name, r.shop_name)  as shop_name,
    true                                    as is_share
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
  'directly and therefore cannot edit.';

-- The lateral in (a) now matches two statuses, so the partial index has to
-- cover both or it stops being used.
drop index if exists assignments_item_accepted_idx;
create index if not exists assignments_item_settled_idx
  on assignments (item_id)
  where response_status in ('accepted', 'discarded');

commit;
