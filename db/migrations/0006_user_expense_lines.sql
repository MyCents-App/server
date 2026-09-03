-- =====================================================================
-- MyCents — 0006: net accepted shares out of the payer's spending
-- =====================================================================
-- Product decision: an expense is what a person SPENT, not what their card
-- was charged. Alice pays ฿600, shares a ฿400 dish with Bob, Bob accepts:
--
--     Alice's history shows ฿200      (her own consumption)
--     Bob's   history shows ฿400      (his share)
--     across both                ฿600  — conserved, nothing double-counted
--
-- This supersedes docs/backend_plan.md §5's sketch, which said an accepted
-- assignment "contributes share_amount to the assignee's expense history"
-- without saying anything about deducting it from the payer. Taken literally
-- that produces ฿1,000 of spending for a ฿600 dinner.
--
-- The view exists so this arithmetic is written ONCE. History, search,
-- category totals, the trend chart and the home-screen comparison must all
-- agree about what a month cost; five hand-written copies of a rule with a
-- `<> owner` clause in it will not stay in agreement.
--
-- RULES ENCODED HERE
-- ------------------
-- 1. Only 'accepted' shares transfer. Pending, rejectedOnce and insisted are
--    unanswered — the payer still carries the amount. rejectedTwice is
--    terminal-unresolved and ALSO stays with the payer: they really did pay,
--    and nobody acknowledged it.
--
--    (backend_plan.md §5 says an unresolved item "stays out of both users'
--    confirmed expense histories". Followed literally the money would simply
--    vanish from every total. Keeping it with the payer is the only reading
--    that conserves the receipt.)
--
-- 2. A share assigned to the payer themselves is ignored in both directions.
--    It is bookkeeping that records the payer's own portion, not a transfer,
--    and counting it would add the amount back on top of what they already
--    hold.
--
-- 3. A fully-shared item leaves the payer a zero line, which is dropped.
--    Alice does not want a ฿0.00 row in her history for a dish she paid for
--    but did not eat; the split view is where she sees that.
--
-- 4. Visibility is unchanged: manual entries always count, scanned items only
--    once their receipt is 'confirmed', and an item with no category yet
--    (migration 0004) never counts.
-- =====================================================================

begin;

drop view if exists user_expense_lines;

create view user_expense_lines
with (security_invoker = true)
as
-- (a) What the payer is left with after accepted shares are taken out.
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
         and a.response_status = 'accepted'
         and a.assignee_user_id <> ei.user_id   -- rule 2
  ) shared on true
 where (ei.receipt_id is null or r.status = 'confirmed')
   and ei.category is not null
   and ei.price - coalesce(shared.away, 0) > 0  -- rule 3

union all

-- (b) Shares this user accepted from somebody else's receipt.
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
   and a.assignee_user_id <> ei.user_id     -- rule 2
   and (ei.receipt_id is null or r.status = 'confirmed')
   and ei.category is not null;

comment on view user_expense_lines is
  'Per-user spending lines with accepted bill-split shares netted out of the '
  'payer and added to the assignee. THE source for history and analytics — '
  'query this, never expense_items directly, or the two halves of the app '
  'will disagree about what a month cost. is_share marks a row the user did '
  'not pay for directly and therefore cannot edit.';

-- The view's own predicates lean on these.
create index if not exists assignments_item_accepted_idx
  on assignments (item_id) where response_status = 'accepted';

commit;
