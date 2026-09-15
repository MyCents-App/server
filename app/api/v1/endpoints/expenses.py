"""Transaction history and manual expense entry.

Backs the Flutter History screen (instructions.md §7.7), Manual Entry (§7.5)
and Expense Detail (§7.8).
"""

from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.core.auth import CurrentUser, current_user
from app.repositories import expenses as repo
from app.schemas.expense import (
    ExpenseOut,
    ExpensePage,
    ExpensePatch,
    ManualExpenseIn,
    ReceiptSummary,
)
from app.services.categorization.pipeline import CATEGORIES

router = APIRouter(tags=["expenses"])


def _out(row) -> ExpenseOut:
    return ExpenseOut(
        id=str(row["id"]),
        name=row["name"],
        name_en=row["name_en"] if "name_en" in row else None,
        price=row["price"],
        quantity=row["quantity"],
        category=row["category"],
        subcategory=row["subcategory"],
        currency=row["currency"],
        expense_date=row["expense_date"],
        pipeline_step=row["pipeline_step"],
        pipeline_confidence=row["pipeline_confidence"],
        matched_on=row["matched_on"],
        is_manual=row["is_manual"],
        is_user_corrected=row["is_user_corrected"],
        receipt_id=str(row["receipt_id"]) if row["receipt_id"] else None,
        shop_name=row["shop_name"] if "shop_name" in row else None,
        shop_name_en=row["shop_name_en"] if "shop_name_en" in row else None,
        is_share=row["is_share"] if "is_share" in row else False,
        created_at=row["created_at"],
    )


def _check_category(category: str | None) -> None:
    if category is not None and category not in CATEGORIES:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Unknown category {category!r}. Expected one of {CATEGORIES}.",
        )


@router.get("/expenses", response_model=ExpensePage)
async def list_expenses(
    date_from: date | None = Query(None, alias="dateFrom"),
    date_to: date | None = Query(None, alias="dateTo"),
    category: list[str] | None = Query(
        None,
        description="Repeat for several: ?category=Transport&category=Shopping. "
                    "Omitted means no category filter.",
    ),
    search: str | None = Query(None, max_length=200),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    user: CurrentUser = Depends(current_user),
) -> ExpensePage:
    """Transaction history, newest first.

    Only confirmed receipts and manual entries appear — a scan the user has
    not approved is not yet an expense.
    """
    for c in category or []:
        _check_category(c)
    rows = await repo.list_items(
        user.uid, date_from, date_to, category, search, limit, offset
    )
    total = await repo.count_items(user.uid, date_from, date_to, category, search)
    return ExpensePage(
        items=[_out(r) for r in rows], total=total, limit=limit, offset=offset
    )


@router.post("/expenses", response_model=ExpenseOut,
             status_code=status.HTTP_201_CREATED)
async def create_manual_expense(
    payload: ManualExpenseIn,
    user: CurrentUser = Depends(current_user),
) -> ExpenseOut:
    """Add an expense by hand — no receipt, no pipeline.

    Stored with is_manual and pipeline_step 6 at full confidence: the user
    chose the category, so it is a decision rather than a guess. It is NOT
    fed to the learning loop, which exists to teach the matcher about
    receipt-printed item names; a hand-typed label carries no such evidence.
    """
    _check_category(payload.category)
    row = await repo.create_manual(
        user.uid, payload.name.strip(), payload.price, payload.category,
        payload.subcategory, payload.expense_date, payload.currency, payload.quantity,
        name_en=payload.name_en.strip() if payload.name_en else None,
    )
    return _out({**dict(row), "shop_name": None})


@router.patch("/expenses/{item_id}", response_model=ExpenseOut)
async def update_expense(
    item_id: str,
    payload: ExpensePatch,
    user: CurrentUser = Depends(current_user),
) -> ExpenseOut:
    """Edit an expense.

    Works for scanned items as well as manual ones — the History screen lets
    a user fix a category long after confirming. It does NOT work on a share
    accepted from someone else's receipt (isShare): its name, price and date
    belong to the payer, and letting the assignee rewrite them would change
    what the payer sees on their own receipt. Those return 422.

    An assignee MAY set their own category and subcategory on such a line
    (migration 0009) — a category is a budgeting opinion about their own
    money, and the two sides of a share are allowed to disagree.
    """
    _check_category(payload.category)
    try:
        row = await repo.update_item(
            user.uid, item_id, payload.name, payload.price,
            payload.category, payload.subcategory, payload.expense_date,
            name_en=payload.name_en,
        )
    except repo.ShareNotEditable as e:
        # Not a 404: the row exists and is genuinely this user's spending.
        # They just cannot rewrite the receipt it came from.
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            f"Only the person who paid can change the {e.field} of a shared "
            "item. You can still categorize your own share.",
        )
    except repo.ExpenseNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Expense not found.")
    return _out({**dict(row), "shop_name": None})


@router.delete("/expenses/{item_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_expense(
    item_id: str,
    user: CurrentUser = Depends(current_user),
) -> None:
    try:
        await repo.delete_item(user.uid, item_id)
    except repo.ExpenseNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Expense not found.")


@router.get("/receipts", response_model=list[ReceiptSummary])
async def list_receipts(
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    include_unconfirmed: bool = Query(
        False, alias="includeUnconfirmed",
        description="Include receipts still in review. Off by default so the "
                    "history screen shows only real expenses; on, so the app "
                    "can offer to resume an abandoned scan.",
    ),
    user: CurrentUser = Depends(current_user),
) -> list[ReceiptSummary]:
    rows = await repo.list_receipts(
        user.uid, limit, offset, confirmed_only=not include_unconfirmed
    )
    return [
        ReceiptSummary(
            id=str(r["id"]),
            shop_name=r["shop_name"],
            shop_name_en=r["shop_name_en"],
            receipt_date=r["receipt_date"],
            total_amount=r["total_amount"],
            items_total=r["items_total"],
            item_count=r["item_count"],
            awaiting_review=r["awaiting_review"],
            currency=r["currency"],
            status=r["status"],
            mode=r["mode"],
            created_at=r["created_at"],
        )
        for r in rows
    ]
