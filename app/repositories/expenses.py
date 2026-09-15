"""expense_items reads: history, search, manual entry, and the analytics
aggregates.

EVERYTHING HERE READS user_expense_lines, NOT expense_items
----------------------------------------------------------
That view (migration 0006) encodes two rules the raw table cannot:

  * Visibility — manual entries always count; scanned items only once their
    receipt is 'confirmed'; an item with no category yet (migration 0004)
    never counts. A receipt in 'categorization_review' holds unreviewed
    guesses, and letting those into analytics would put a silent null slice
    in the donut.

  * Net shares — an accepted bill-split share is deducted from whoever paid
    and added to whoever accepted it. Alice pays ฿600, shares ฿400 with Bob,
    Bob accepts: Alice sees ฿200, Bob sees ฿400. An expense is what a person
    SPENT, not what their card was charged.

Querying expense_items directly here would silently reintroduce both bugs.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import asyncpg

from app.db import session

# The view already applies visibility and share-netting, and already
# coalesces the date, so a query here is just a filter over it.
EFFECTIVE_DATE = "el.expense_date"

_BASE = """
  from user_expense_lines el
 where el.user_id = $1
"""


class ExpenseNotFound(Exception):
    pass


async def list_items(
    user_id: str,
    date_from: date | None = None,
    date_to: date | None = None,
    categories: list[str] | None = None,
    search: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> list[asyncpg.Record]:
    """Transaction history, newest first.

    `categories` filters to ANY of the given categories. Empty or None means
    no filter at all — an empty list is "the user cleared the filter", not
    "match nothing".
    """
    return await session.fetch_all(
        f"""
        select el.line_id as id, el.name, el.name_en, el.amount as price, el.quantity,
               el.category, el.subcategory, el.currency, el.pipeline_step,
               el.pipeline_confidence, el.matched_on, el.is_manual,
               el.is_user_corrected, el.created_at, el.expense_date,
               el.receipt_id, el.shop_name, el.shop_name_en, el.is_share
        {_BASE}
          and ($2::date is null or {EFFECTIVE_DATE} >= $2)
          and ($3::date is null or {EFFECTIVE_DATE} <= $3)
          and ($4::text[] is null or cardinality($4::text[]) = 0
               or el.category::text = any($4::text[]))
          -- Search covers the item and the shop it came from, so "7-Eleven"
          -- finds a receipt's items even though none of them say "7-Eleven".
          and ($5::text  is null or el.name ilike '%%' || $5 || '%%'
                                 or el.name_en ilike '%%' || $5 || '%%'
                                 or el.shop_name ilike '%%' || $5 || '%%')
        order by el.expense_date desc, el.created_at desc
        limit $6 offset $7;
        """,
        user_id, date_from, date_to, categories, search, limit, offset,
    )


async def count_items(
    user_id: str,
    date_from: date | None = None,
    date_to: date | None = None,
    categories: list[str] | None = None,
    search: str | None = None,
) -> int:
    return await session.fetch_value(
        f"""
        select count(*)
        {_BASE}
          and ($2::date is null or {EFFECTIVE_DATE} >= $2)
          and ($3::date is null or {EFFECTIVE_DATE} <= $3)
          and ($4::text[] is null or cardinality($4::text[]) = 0
               or el.category::text = any($4::text[]))
          and ($5::text  is null or el.name ilike '%%' || $5 || '%%'
                                 or el.name_en ilike '%%' || $5 || '%%'
                                 or el.shop_name ilike '%%' || $5 || '%%');
        """,
        user_id, date_from, date_to, categories, search,
    )


async def list_receipts(
    user_id: str, limit: int = 50, offset: int = 0, confirmed_only: bool = True
) -> list[asyncpg.Record]:
    """Receipt-level history, with each receipt's item count and sum.

    This one deliberately reads expense_items, NOT user_expense_lines: it
    describes the receipt as printed — every line on it and what the payer
    was charged — which is what the receipt-detail screen shows. Netting
    accepted shares out here would make the receipt disagree with the paper
    in the user's hand. The netted view is for spending totals; this is for
    the document.
    """
    return await session.fetch_all(
        """
        select r.id, r.shop_name, r.shop_name_en, r.receipt_date, r.total_amount, r.tax_amount,
               r.basket_discount, r.currency, r.status, r.mode, r.created_at,
               count(ei.id)                                   as item_count,
               coalesce(sum(ei.price), 0)                     as items_total,
               count(ei.id) filter (where ei.category is null) as awaiting_review
          from receipts r
          left join expense_items ei on ei.receipt_id = r.id
         where r.user_id = $1
           and ($4 is false or r.status = 'confirmed')
         group by r.id
         order by coalesce(r.receipt_date, r.created_at::date) desc, r.created_at desc
         limit $2 offset $3;
        """,
        user_id, limit, offset, confirmed_only,
    )


async def create_manual(
    user_id: str,
    name: str,
    price: Decimal,
    category: str,
    subcategory: str | None,
    expense_date: date | None,
    currency: str,
    quantity: Decimal | None,
    name_en: str | None = None,
) -> asyncpg.Record:
    """A manually entered expense: no receipt, no pipeline, is_manual = true."""
    return await session.fetch_one(
        """
        insert into expense_items
            (user_id, receipt_id, name, quantity, price, currency, category,
             subcategory, pipeline_step, pipeline_confidence, matched_on,
             is_manual, is_user_corrected, expense_date, name_en)
        values ($1, null, $2, $3, $4, $5, $6, $7, 6, 1.0, null, true, false,
                coalesce($8, current_date), $9)
        returning id, name, name_en, price, quantity, category, subcategory, currency,
                  pipeline_step, pipeline_confidence, matched_on, is_manual,
                  is_user_corrected, created_at, expense_date, receipt_id;
        """,
        user_id, name, quantity, price, currency, category, subcategory, expense_date,
        name_en,
    )


async def update_item(
    user_id: str,
    item_id: str,
    name: str | None,
    price: Decimal | None,
    category: str | None,
    subcategory: str | None,
    expense_date: date | None,
    name_en: str | None = None,
) -> asyncpg.Record:
    """Edit a row the user actually owns.

    Writes go to expense_items, never the view: a share line the user merely
    accepted belongs to somebody else's receipt, and the `user_id = $1` guard
    is what stops an assignee editing the payer's item.
    """
    row = await session.fetch_one(
        """
        update expense_items ei
           set name         = coalesce($3, ei.name),
               name_en      = coalesce($8, ei.name_en),
               price        = coalesce($4, ei.price),
               category     = coalesce($5::expense_category, ei.category),
               subcategory  = coalesce($6, ei.subcategory),
               expense_date = coalesce($7, ei.expense_date),
               is_user_corrected = case when $5 is not null and not ei.is_manual
                                        then true else ei.is_user_corrected end
         where ei.id = $2::uuid and ei.user_id = $1
        returning ei.id, ei.name, ei.name_en, ei.price, ei.quantity, ei.category,
                  ei.subcategory, ei.currency, ei.pipeline_step, ei.pipeline_confidence,
                  ei.matched_on, ei.is_manual, ei.is_user_corrected,
                  ei.created_at, ei.expense_date, ei.receipt_id;
        """,
        user_id, item_id, name, price, category, subcategory, expense_date, name_en,
    )
    if row is None:
        return await _update_share_category(
            user_id, item_id, name, price, category, subcategory, expense_date, name_en
        )
    return row


class ShareNotEditable(Exception):
    """An assignee tried to change something that is not theirs to change."""

    def __init__(self, field: str) -> None:
        self.field = field
        super().__init__(field)


async def _update_share_category(
    user_id: str,
    line_id: str,
    name: str | None,
    price: Decimal | None,
    category: str | None,
    subcategory: str | None,
    expense_date: date | None,
    name_en: str | None = None,
) -> asyncpg.Record:
    """Categorise a share the caller ACCEPTED from someone else's receipt.

    The id on a share line is the ASSIGNMENT id, not an expense_items id, so
    the update above cannot match it. A category is a budgeting opinion about
    the caller's own money, so they may set their own (migration 0009) — but
    name, price and date describe the RECEIPT and stay the payer's, because an
    assignee rewriting those would silently change another person's records.
    """
    if name is not None or name_en is not None or price is not None or expense_date is not None:
        raise ShareNotEditable("name, price and date")

    row = await session.fetch_one(
        """
        update assignments a
           set category    = coalesce($3::expense_category, a.category),
               subcategory = coalesce($4, a.subcategory)
          from expense_items ei
         where a.id = $2::uuid
           and a.assignee_user_id = $1
           and a.response_status = 'accepted'
           and ei.id = a.item_id
        returning a.id, ei.name, ei.name_en, a.share_amount as price,
                  null::numeric as quantity,
                  coalesce(a.category, ei.category)       as category,
                  coalesce(a.subcategory, ei.subcategory) as subcategory,
                  ei.currency, ei.pipeline_step, ei.pipeline_confidence,
                  ei.matched_on, false as is_manual, true as is_user_corrected,
                  a.created_at,
                  coalesce(ei.expense_date, ei.created_at::date) as expense_date,
                  ei.receipt_id;
        """,
        user_id, line_id, category, subcategory,
    )
    if row is None:
        raise ExpenseNotFound(line_id)
    return row


async def delete_item(user_id: str, item_id: str) -> None:
    deleted = await session.fetch_value(
        "delete from expense_items where id = $2::uuid and user_id = $1 returning 1;",
        user_id, item_id,
    )
    if deleted is None:
        raise ExpenseNotFound(item_id)


# --------------------------------------------------------------------------
# Analytics
# --------------------------------------------------------------------------

async def spending_by_category(
    user_id: str, date_from: date | None, date_to: date | None
) -> list[asyncpg.Record]:
    return await session.fetch_all(
        f"""
        select el.category, sum(el.amount) as total, count(*) as item_count
        {_BASE}
          and ($2::date is null or {EFFECTIVE_DATE} >= $2)
          and ($3::date is null or {EFFECTIVE_DATE} <= $3)
         group by el.category
         order by total desc;
        """,
        user_id, date_from, date_to,
    )


async def spending_by_subcategory(
    user_id: str, category: str, date_from: date | None, date_to: date | None
) -> list[asyncpg.Record]:
    """Drill-down for one category. Null subcategory is reported as 'Other'
    rather than dropped — the amounts must still add up to the category
    total the user just tapped."""
    return await session.fetch_all(
        f"""
        select coalesce(el.subcategory, 'Other') as subcategory,
               sum(el.amount) as total, count(*) as item_count
        {_BASE}
          and el.category = $2::expense_category
          and ($3::date is null or {EFFECTIVE_DATE} >= $3)
          and ($4::date is null or {EFFECTIVE_DATE} <= $4)
         group by 1
         order by total desc;
        """,
        user_id, category, date_from, date_to,
    )


async def spending_trend(
    user_id: str, date_from: date, date_to: date
) -> list[asyncpg.Record]:
    """Daily totals across the range.

    generate_series fills days with no spending as 0. Without it the chart
    would join Monday straight to Friday and imply steady spending across a
    gap where there was none.
    """
    return await session.fetch_all(
        f"""
        with days as (
            select generate_series($2::date, $3::date, interval '1 day')::date as day
        ),
        totals as (
            select {EFFECTIVE_DATE} as day, sum(el.amount) as total
            {_BASE}
              and {EFFECTIVE_DATE} between $2 and $3
             group by 1
        )
        select d.day, coalesce(t.total, 0) as total
          from days d left join totals t on t.day = d.day
         order by d.day;
        """,
        user_id, date_from, date_to,
    )


async def period_summary(
    user_id: str,
    date_from: date,
    date_to: date,
    prev_from: date,
    prev_to: date,
) -> asyncpg.Record:
    """Totals for a period and for an explicitly-supplied comparison window.

    The caller decides what "the previous period" means — for a named period
    that is the same span one calendar month/week/year back, which is not the
    same thing as the days immediately preceding. See
    analytics.shift_back_one_period.
    """
    return await session.fetch_one(
        f"""
        select
          coalesce(sum(el.amount) filter (
            where {EFFECTIVE_DATE} between $2 and $3), 0)   as current_total,
          count(*) filter (
            where {EFFECTIVE_DATE} between $2 and $3)        as current_count,
          coalesce(sum(el.amount) filter (
            where {EFFECTIVE_DATE} between $4 and $5), 0)   as previous_total
        {_BASE}
          and ({EFFECTIVE_DATE} between $2 and $3
               or {EFFECTIVE_DATE} between $4 and $5);
        """,
        user_id, date_from, date_to, prev_from, prev_to,
    )
