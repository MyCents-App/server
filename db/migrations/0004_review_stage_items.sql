-- =====================================================================
-- MyCents — 0004: let an item exist before it has a category
-- =====================================================================
-- The scan flow has a review gate between categorization and confirmation:
--
--   engine -> user confirms extraction -> POST /receipts/categorize
--     -> pipeline runs, rows are written, status = 'categorization_review'
--     -> user fixes the "Needs Your Input" items  (PATCH .../items/{id})
--     -> POST /receipts/{id}/confirm              status = 'confirmed'
--
-- Rows are written at the categorize step, not at confirm, because PATCH
-- needs a stable item id to address and because a crash mid-review should
-- not lose the scan. But ~54% of real items reach stage 6 with NO category
-- (measured over the gold corpus — see scripts/measure_pipeline_coverage.py),
-- and `category` was NOT NULL, so those rows could not be stored at all.
--
-- Two options were open: invent a placeholder category, or allow null.
-- A placeholder loses the distinction between "the pipeline chose this" and
-- "nobody has chosen yet" — exactly the distinction the review screen is
-- built on, and the thing analytics must not count. So: null means
-- "awaiting review", and the application refuses to confirm a receipt while
-- any of its items is still null.
--
-- The invariant is enforced in application code rather than by a constraint,
-- because it is a property of the receipt's lifecycle stage, not of a row in
-- isolation: the same row is legitimately null before confirm and must not be
-- after. A table-level check cannot see that, and a cross-row trigger would
-- be heavier than the rule deserves. The partial index below makes the
-- "still needs review" query cheap, which is how the rule is actually
-- evaluated.
-- =====================================================================

begin;

alter table expense_items alter column category drop not null;

comment on column expense_items.category is
  'Null means the item is still awaiting user review (pipeline stage 6). '
  'A receipt cannot be confirmed while any of its items is null, and '
  'analytics must exclude receipts that are not yet confirmed.';

-- Answers "does this receipt still have unreviewed items?" with an index
-- scan instead of a table scan, on the exact predicate /confirm checks.
create index if not exists expense_items_awaiting_review_idx
  on expense_items (receipt_id)
  where category is null;

commit;
