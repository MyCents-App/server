"""receipts / receipt_images / expense_items access, plus the step-6
learning-loop write back into products."""

from __future__ import annotations

import logging
from decimal import Decimal

import asyncpg

from app.db import session
from app.schemas.receipt import CategorizeRequest
from app.services.categorization import pipeline, shop_context
from app.services.translation import live as live_translation
from app.services.categorization.matcher import is_tax_line, normalize

logger = logging.getLogger(__name__)

# Σ(items) + tax − discount vs the printed total. Same 3% band the engine
# uses (engine/task.md §5), so the server does not disagree with the engine
# about whether a receipt reconciles.
RECONCILE_TOLERANCE = Decimal("0.03")


class ReceiptNotFound(Exception):
    pass


class ItemsAwaitingReview(Exception):
    """Confirm was attempted while some items still have no category."""

    def __init__(self, count: int):
        self.count = count
        super().__init__(f"{count} item(s) still need a category")


async def create_and_categorize(
    user_id: str,
    payload: CategorizeRequest,
    duplicate_suspects: set[int] | None = None,
) -> str:
    """Persist the confirmed draft and run the pipeline over its items.

    Everything happens in ONE transaction: a receipt with half its items
    written is worse than no receipt at all, and the client would have no way
    to tell the difference.

    `duplicate_suspects` holds indices into `payload.items` that a multi-page
    capture may have doubled without proving it — see page_overlap. They are
    stored as-is and flagged, so the review screen can point at them.

    Returns the new receipt id.
    """
    suspect_names = {
        (payload.items[i].name, payload.items[i].price)
        for i in (duplicate_suspects or set())
        if 0 <= i < len(payload.items)
    }
    await pipeline.reference.ensure_loaded()

    # Split tax rows out of items before anything is stored. The engine emits
    # VAT as an item (engine/task.md rule 3); it is not a purchase and must
    # never be categorized. It belongs on receipts.tax_amount (migration
    # 0002), otherwise it lands in a spending category and corrupts every
    # per-category total in analytics.
    product_items = []
    lifted_tax = Decimal("0")
    for item in payload.items:
        if is_tax_line(item.name):
            lifted_tax += item.price
        else:
            product_items.append(item)

    tax_amount = payload.tax_amount
    if tax_amount is None and lifted_tax > 0:
        tax_amount = lifted_tax
    elif lifted_tax > 0 and tax_amount is not None and lifted_tax != tax_amount:
        # Trust the explicit field, but say so — a mismatch means the engine
        # and the item list disagree about the tax.
        logger.warning(
            "tax mismatch: taxAmount=%s but tax rows sum to %s; keeping taxAmount",
            tax_amount, lifted_tax,
        )

    # Receipt-level context, resolved once for the whole basket.
    shop = shop_context.resolve(payload.shop_name)
    if shop:
        logger.info("shop context: %r -> %s (%s)",
                    payload.shop_name, shop.category, shop.matched_on)
    # Stages 1-4 per item, then — for what they leave — the category the
    # extraction model already wrote into the draft (pipeline.categorize_batch).
    # No second engine call: the label rode along with the item name.
    matches = await pipeline.categorize_batch(
        [{"name": i.name, "name_en": i.name_en,
          "category": i.category, "subcategory": i.subcategory}
         for i in product_items],
        shop, user_id,
    )

    # Names the catalog had no English for, and which the phone either could
    # not translate or translated badly (ML Kit renders "หอมใหญ่ปอกเปลือก" as
    # "Michaen, peeled"). One batched call, and whatever comes back is stored
    # on the item — the learning loop then copies it into products.name_alt,
    # so the same item never costs a translation twice. Failure here is
    # silent and leaves the phone's version.
    live_english: dict[str, str] = {}
    untranslated = [
        item.name for item, match in zip(product_items, matches)
        if not match.name_alt
    ]
    if untranslated:
        live_english = await live_translation.translate_names(untranslated)

    pool = session.get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            receipt_id = await conn.fetchval(
                """
                insert into receipts (user_id, shop_name, receipt_date, total_amount,
                                      currency, ocr_engine, status, mode,
                                      tax_amount, basket_discount, shop_name_en)
                values ($1, $2, $3, $4, $5, $6, 'categorization_review', $7, $8, $9, $10)
                returning id;
                """,
                user_id, payload.shop_name, payload.receipt_date, payload.total_amount,
                payload.currency, payload.ocr_engine, payload.mode,
                tax_amount, payload.basket_discount, payload.shop_name_en,
            )

            # sequence_index is the capture order and it matters: extraction
            # concatenates per-page OCR text in this order so an item split
            # across a page tear rejoins correctly.
            for index, text in enumerate(payload.ocr_texts):
                await conn.execute(
                    """
                    insert into receipt_images (receipt_id, sequence_index, ocr_raw_text)
                    values ($1, $2, $3);
                    """,
                    receipt_id, index, text,
                )

            for item, match in zip(product_items, matches):
                await conn.execute(
                    """
                    insert into expense_items
                        (user_id, receipt_id, name, quantity, price, currency,
                         category, subcategory, pipeline_step, pipeline_confidence,
                         matched_on, is_manual, is_user_corrected, expense_date,
                         is_duplicate_suspect, name_en, name_en_source)
                    values ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11,
                            false, false, $12, $13, $14, $15::name_en_source);
                    """,
                    user_id, receipt_id, item.name, item.quantity, item.price,
                    payload.currency,
                    match.category,           # null => awaiting review (0004)
                    match.subcategory,
                    match.step,
                    Decimal(str(match.confidence)) if match.category else None,
                    match.matched_on,
                    payload.receipt_date,
                    (item.name, item.price) in suspect_names,
                    # Catalog first (a retailer wrote it, or a user fixed
                    # it), then Azure, then the phone's ML Kit — which is
                    # offline and free but visibly the weakest of the three.
                    (match.name_alt
                     or live_english.get(item.name)
                     or item.name_en),
                    _name_en_source(item, match, live_english),
                )

    return str(receipt_id)


def _name_en_source(item, match, live_english: dict[str, str]) -> str | None:
    """Where this item's English came from — and therefore whether the
    learning loop may speak for everyone with it (migration 0014).

    The user's own edit wins even over the catalog: they were looking at the
    receipt, and the catalog row may be what they were correcting.
    """
    if item.name_en and item.name_en_edited:
        return "user"
    if match.name_alt:
        return "catalog"
    if live_english.get(item.name):
        return "azure"
    if item.name_en:
        return "device"
    return None


async def get(user_id: str, receipt_id: str) -> asyncpg.Record:
    row = await session.fetch_one(
        """
        select id, shop_name, shop_name_en, receipt_date, total_amount, tax_amount,
               basket_discount, currency, status, mode, created_at
          from receipts
         where id = $1::uuid and user_id = $2;
        """,
        receipt_id, user_id,
    )
    if row is None:
        # Same error whether it does not exist or belongs to someone else —
        # never confirm the existence of another user's receipt.
        raise ReceiptNotFound(receipt_id)
    return row


async def list_items(receipt_id: str) -> list[asyncpg.Record]:
    return await session.fetch_all(
        """
        select id, name, name_en, price, quantity, category, subcategory,
               pipeline_step, pipeline_confidence, matched_on, is_user_corrected,
               is_duplicate_suspect
          from expense_items
         where receipt_id = $1::uuid
         order by created_at, id;
        """,
        receipt_id,
    )


async def patch_item(
    user_id: str,
    receipt_id: str,
    item_id: str,
    category: str | None,
    subcategory: str | None,
    name: str | None,
    price: Decimal | None,
    name_en: str | None = None,
) -> asyncpg.Record:
    """Apply a user override.

    Setting a category by hand marks the row is_user_corrected and pins it to
    stage 6 with full confidence: it is now a human decision, not a pipeline
    guess, and the learning loop reads that flag at confirm time.
    """
    row = await session.fetch_one(
        """
        update expense_items ei
           set name              = coalesce($4, ei.name),
               name_en           = coalesce($8, ei.name_en),
               -- Typed on the review screen, so it is a human's answer and
               -- the learning loop may share it (0014).
               name_en_source    = case when $8 is not null then 'user'::name_en_source
                                        else ei.name_en_source end,
               price             = coalesce($5, ei.price),
               category          = coalesce($6::expense_category, ei.category),
               subcategory       = case when $6 is not null then $7
                                        else coalesce($7, ei.subcategory) end,
               is_user_corrected = case when $6 is not null then true
                                        else ei.is_user_corrected end,
               pipeline_step     = case when $6 is not null then 6
                                        else ei.pipeline_step end,
               pipeline_confidence = case when $6 is not null then 1.0
                                          else ei.pipeline_confidence end
          from receipts r
         where ei.id = $3::uuid
           and ei.receipt_id = $2::uuid
           and r.id = ei.receipt_id
           and r.user_id = $1
        returning ei.id, ei.name, ei.name_en, ei.price, ei.quantity, ei.category,
                  ei.subcategory, ei.pipeline_step, ei.pipeline_confidence,
                  ei.matched_on, ei.is_user_corrected;
        """,
        user_id, receipt_id, item_id, name, price, category, subcategory, name_en,
    )
    if row is None:
        raise ReceiptNotFound(f"{receipt_id}/{item_id}")
    return row


async def count_awaiting_review(receipt_id: str) -> int:
    return await session.fetch_value(
        "select count(*) from expense_items "
        " where receipt_id = $1::uuid and category is null;",
        receipt_id,
    )


async def confirm(user_id: str, receipt_id: str, learn: bool) -> int:
    """Mark the receipt confirmed; optionally run the learning loop.

    Refuses while any item still has no category — a confirmed receipt with
    uncategorized items would silently drop out of every analytics total.

    Returns the number of products learned.
    """
    await get(user_id, receipt_id)  # ownership check

    outstanding = await count_awaiting_review(receipt_id)
    if outstanding:
        raise ItemsAwaitingReview(outstanding)

    learned = 0
    pool = session.get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute(
                "update receipts set status = 'confirmed' where id = $1::uuid;",
                receipt_id,
            )

            if learn:
                # THE LEARNING LOOP. Every category the user picked by hand
                # becomes a product row, so the identical item is a stage-1
                # exact match on the next receipt. With ~54% of real items
                # currently reaching user review, this is the main mechanism
                # that brings that number down over time.
                rows = await conn.fetch(
                    """
                    select name, name_en, name_en_source, category, subcategory
                      from expense_items
                     where receipt_id = $1::uuid
                       and is_user_corrected
                       and category is not null;
                    """,
                    receipt_id,
                )
                for row in rows:
                    # Only a human's English reaches the shared catalog. A
                    # machine translation still shows on this receipt; it
                    # just does not become reference data for everyone
                    # (migration 0014).
                    name_en = (row["name_en"] or "").strip() or None
                    if row["name_en_source"] != "user":
                        name_en = None
                    # products has no unique constraint on name alone, so
                    # check first rather than accumulating duplicates that
                    # would each have to be scanned at stage 2.
                    existing = await conn.fetchrow(
                        """
                        select id, source, category, confirmed_by
                          from products where lower(name) = $1 limit 1;
                        """,
                        normalize(row["name"]),
                    )
                    if existing:
                        # Already known. Two things may still be learned:
                        # the English, if none was recorded (0012), and — for
                        # a row another account added — this account's
                        # agreement, which is what makes it visible to
                        # everyone else (0013). Agreement means the SAME
                        # category; a different pick is a dispute, not a
                        # confirmation, and changes nothing.
                        agrees = (
                            existing["source"] == "user_added"
                            and existing["category"] == row["category"]
                            and user_id not in existing["confirmed_by"]
                        )
                        await conn.execute(
                            """
                            update products
                               set name_alt     = coalesce(name_alt, $2),
                                   confirmed_by = case when $3
                                        then array_append(confirmed_by, $4)
                                        else confirmed_by end
                             where id = $1;
                            """,
                            existing["id"], name_en, agrees, user_id,
                        )
                        continue
                    await conn.execute(
                        """
                        insert into products
                            (name, name_alt, category, subcategory, source,
                             added_by, confirmed_by)
                        values ($1, $2, $3, $4, 'user_added', $5, array[$5]);
                        """,
                        row["name"].strip(), name_en, row["category"],
                        row["subcategory"], user_id,
                    )
                    learned += 1

    if learned:
        logger.info("learning loop: %s new product(s) from receipt %s", learned, receipt_id)
    return learned


def reconciles(
    items_total: Decimal,
    tax: Decimal | None,
    discount: Decimal | None,
    total: Decimal | None,
) -> bool | None:
    """Σ(items) + tax − discount ≈ total, within 3%.

    None when there is no printed total to check against — absence of a
    total is not a reconciliation failure, and reporting it as one would
    train users to ignore the flag.
    """
    if total is None or total == 0:
        return None
    expected = items_total + (tax or Decimal("0")) - (discount or Decimal("0"))
    return abs(expected - total) <= (abs(total) * RECONCILE_TOLERANCE)
