"""History, manual-entry and analytics schemas."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field


class ExpenseOut(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: str
    name: str
    # Display-only English rendering (migration 0012); null when unknown.
    name_en: str | None = Field(default=None, serialization_alias="nameEn")
    price: Decimal
    quantity: Decimal | None = None
    category: str | None = None
    subcategory: str | None = None
    currency: str = "THB"
    expense_date: date | None = Field(default=None, serialization_alias="expenseDate")
    pipeline_step: int | None = Field(default=None, serialization_alias="pipelineStep")
    pipeline_confidence: Decimal | None = Field(
        default=None, serialization_alias="pipelineConfidence")
    matched_on: str | None = Field(default=None, serialization_alias="matchedOn")
    is_manual: bool = Field(default=False, serialization_alias="isManual")
    is_user_corrected: bool = Field(default=False, serialization_alias="isUserCorrected")
    receipt_id: str | None = Field(default=None, serialization_alias="receiptId")
    shop_name: str | None = Field(default=None, serialization_alias="shopName")
    shop_name_en: str | None = Field(default=None, serialization_alias="shopNameEn")
    is_share: bool = Field(default=False, serialization_alias="isShare")
    """True when this line is a bill-split share the user accepted from
    someone else's receipt. It counts toward their spending but belongs to
    another person's receipt, so it is READ-ONLY — PATCH/DELETE will 404."""
    created_at: datetime = Field(serialization_alias="createdAt")


class ExpensePage(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    items: list[ExpenseOut]
    total: int
    limit: int
    offset: int


class ManualExpenseIn(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    name: str = Field(min_length=1, max_length=500)
    name_en: str | None = Field(default=None, alias="nameEn", max_length=500)
    price: Decimal = Field(ge=0)
    category: str
    subcategory: str | None = None
    expense_date: date | None = Field(default=None, alias="expenseDate")
    currency: str = Field(default="THB", max_length=3)
    quantity: Decimal | None = Field(default=None, gt=0)


class ExpensePatch(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    name: str | None = Field(default=None, min_length=1, max_length=500)
    name_en: str | None = Field(default=None, alias="nameEn", min_length=1, max_length=500)
    price: Decimal | None = Field(default=None, ge=0)
    category: str | None = None
    subcategory: str | None = None
    expense_date: date | None = Field(default=None, alias="expenseDate")


class ReceiptSummary(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: str
    shop_name: str | None = Field(default=None, serialization_alias="shopName")
    shop_name_en: str | None = Field(default=None, serialization_alias="shopNameEn")
    receipt_date: date | None = Field(default=None, serialization_alias="receiptDate")
    total_amount: Decimal | None = Field(default=None, serialization_alias="totalAmount")
    items_total: Decimal = Field(serialization_alias="itemsTotal")
    item_count: int = Field(serialization_alias="itemCount")
    awaiting_review: int = Field(serialization_alias="awaitingReview")
    currency: str = "THB"
    status: str
    mode: str
    created_at: datetime = Field(serialization_alias="createdAt")


class CategoryTotal(BaseModel):
    category: str
    total: Decimal
    item_count: int = Field(serialization_alias="itemCount")
    share: float
    """Fraction of the period's spending, 0..1 — saves the client recomputing
    it for the donut chart and keeps every client agreeing on the number."""


class SubcategoryTotal(BaseModel):
    subcategory: str
    total: Decimal
    item_count: int = Field(serialization_alias="itemCount")


class DailyTotal(BaseModel):
    day: date
    total: Decimal


class PeriodSummary(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    date_from: date = Field(serialization_alias="dateFrom")
    date_to: date = Field(serialization_alias="dateTo")
    total: Decimal
    item_count: int = Field(serialization_alias="itemCount")
    previous_from: date = Field(serialization_alias="previousFrom")
    previous_to: date = Field(serialization_alias="previousTo")
    previous_total: Decimal = Field(serialization_alias="previousTotal")
    change_pct: float | None = Field(default=None, serialization_alias="changePct")
    """Percent change vs the preceding equal-length period. Null when there
    is no previous spending — a jump from zero is not a meaningful percent
    and rendering "+infinity%" on the home screen would be worse than
    rendering nothing."""
    currency: str = "THB"
