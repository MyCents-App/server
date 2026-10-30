"""The scan flow's server half.

    engine -> app (user confirms extraction)
      -> POST /receipts/categorize        pipeline runs, rows persisted
      -> PATCH /receipts/{id}/items/{iid} user fixes what needs review
      -> POST /receipts/{id}/confirm      receipt joins the expense history
"""

from __future__ import annotations

import logging

from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, status

from app.core.auth import CurrentUser, current_user
from app.core.ratelimit import categorize_limit
from app.repositories import receipts as repo
from app.schemas.receipt import (
    CategorizedItemOut,
    CategorizeRequest,
    ConfirmRequest,
    ConfirmResponse,
    ItemPatch,
    ReceiptOut,
)
from app.services.categorization.pipeline import CATEGORIES, alternatives
from app.services.page_overlap import dedupe_overlapping_items

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/receipts", tags=["receipts"])


def _item_out(row) -> CategorizedItemOut:
    return CategorizedItemOut(
        id=str(row["id"]),
        name=row["name"],
        name_en=row["name_en"] if "name_en" in row else None,
        price=row["price"],
        quantity=row["quantity"],
        category=row["category"],
        subcategory=row["subcategory"],
        pipeline_step=row["pipeline_step"],
        pipeline_confidence=row["pipeline_confidence"],
        matched_on=row["matched_on"],
        # Null category IS the "awaiting review" state (migration 0004).
        needs_review=row["category"] is None,
        is_user_corrected=row["is_user_corrected"],
        is_duplicate_suspect=(
            row["is_duplicate_suspect"]
            if "is_duplicate_suspect" in row else False
        ),
        category_alternatives=(
            alternatives(row["category"], row["name"])
            if row["category"] is not None else []
        ),
    )


async def _assemble(user_id: str, receipt_id: str) -> ReceiptOut:
    receipt = await repo.get(user_id, receipt_id)
    items = await repo.list_items(receipt_id)
    out = [_item_out(r) for r in items]
    items_total = sum((r["price"] for r in items), Decimal("0"))
    return ReceiptOut(
        id=str(receipt["id"]),
        shop_name=receipt["shop_name"],
        shop_name_en=receipt["shop_name_en"],
        receipt_date=receipt["receipt_date"],
        total_amount=receipt["total_amount"],
        tax_amount=receipt["tax_amount"],
        basket_discount=receipt["basket_discount"],
        currency=receipt["currency"],
        status=receipt["status"],
        mode=receipt["mode"],
        created_at=receipt["created_at"],
        items=out,
        items_needing_review=sum(1 for i in out if i.needs_review),
        reconciles=repo.reconciles(
            items_total, receipt["tax_amount"],
            receipt["basket_discount"], receipt["total_amount"],
        ),
    )


@router.post("/categorize", response_model=ReceiptOut,
             status_code=status.HTTP_201_CREATED)
async def categorize(
    payload: CategorizeRequest,
    user: CurrentUser = Depends(categorize_limit.dependency()),
) -> ReceiptOut:
    """Persist a user-confirmed extraction draft and categorize its items.

    The receipt lands in `categorization_review`, not `confirmed` — it is not
    part of the user's expense history until they confirm. Items the pipeline
    could not resolve are stored with a null category and reported in
    `itemsNeedingReview`, which drives the review screen's "Needs Your Input"
    section.
    """
    if not payload.items:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="A receipt must carry at least one item.",
        )

    # A long receipt shot as overlapping photos can arrive with the shared
    # region extracted twice, when the two OCR passes read it differently
    # enough that the engine's line-level stitch finds no seam. Judged against
    # the printed total, never on a name match alone — see page_overlap.
    # ocr_texts carries one entry per captured page, so its length is the
    # photo count — and a receipt shot in one photo has no seam to look for.
    overlap = dedupe_overlapping_items(
        payload.items,
        payload.total_amount,
        page_count=max(len(payload.ocr_texts), 1),
    )
    if overlap.removed_count:
        logger.info(
            "receipt overlap: dropped %d duplicate line(s) for %s, "
            "items %s -> %s against a printed total of %s (%s)",
            overlap.removed_count,
            user.uid,
            overlap.before,
            overlap.after,
            payload.total_amount,
            ", ".join(f"{i.name} {i.price}" for i in overlap.removed),
        )
        payload = payload.model_copy(update={"items": overlap.kept})

    # Suspects are kept, not deleted: nothing here can say which of two
    # disagreeing prices is the real one, and deleting the wrong copy cannot
    # be undone. They are flagged so the review screen points at them.
    suspect_indices = {
        i for i, item in enumerate(overlap.kept)
        if any(s is item for s in overlap.suspects)
    }
    if suspect_indices:
        logger.info(
            "receipt overlap: %d line(s) flagged for review for %s (%s)",
            len(suspect_indices), user.uid,
            ", ".join(f"{i.name} {i.price}" for i in overlap.suspects),
        )
    receipt_id = await repo.create_and_categorize(
        user.uid, payload, duplicate_suspects=suspect_indices
    )
    return await _assemble(user.uid, receipt_id)


@router.get("/{receipt_id}", response_model=ReceiptOut)
async def get_receipt(
    receipt_id: str,
    user: CurrentUser = Depends(current_user),
) -> ReceiptOut:
    try:
        return await _assemble(user.uid, receipt_id)
    except repo.ReceiptNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Receipt not found.")


@router.patch("/{receipt_id}/items/{item_id}", response_model=CategorizedItemOut)
async def patch_item(
    receipt_id: str,
    item_id: str,
    payload: ItemPatch,
    user: CurrentUser = Depends(current_user),
) -> CategorizedItemOut:
    """Apply a user override to one item.

    Setting `category` marks the row user-corrected, which is what the
    learning loop reads at confirm time.
    """
    if payload.category is not None and payload.category not in CATEGORIES:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Unknown category {payload.category!r}. Expected one of {CATEGORIES}.",
        )
    try:
        row = await repo.patch_item(
            user.uid, receipt_id, item_id,
            payload.category, payload.subcategory, payload.name, payload.price,
            name_en=payload.name_en,
        )
    except repo.ReceiptNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Item not found on that receipt.")
    return _item_out(row)


@router.post("/{receipt_id}/confirm", response_model=ConfirmResponse)
async def confirm(
    receipt_id: str,
    payload: ConfirmRequest | None = None,
    user: CurrentUser = Depends(current_user),
) -> ConfirmResponse:
    """Confirm the receipt and close the learning loop.

    Refused while any item still lacks a category: a confirmed receipt with
    uncategorized items would silently vanish from analytics totals, which is
    worse than an error the user can act on.
    """
    payload = payload or ConfirmRequest()
    try:
        learned = await repo.confirm(user.uid, receipt_id, learn=payload.learn)
    except repo.ReceiptNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Receipt not found.")
    except repo.ItemsAwaitingReview as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"{exc.count} item(s) still need a category. "
                "Set them via PATCH /receipts/{id}/items/{item_id} first."
            ),
        )
    return ConfirmResponse(
        receipt=await _assemble(user.uid, receipt_id),
        products_learned=learned,
    )
