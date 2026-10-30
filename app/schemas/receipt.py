"""Receipt schemas.

The request shape mirrors what the extraction engine returns
(engine/task.md §2) after the user has confirmed it in the app, with the
field names camelCased for the Flutter client.

Money is carried as Decimal, never float. Item prices are LINE TOTALS, not
unit prices — engine/task.md rule 5 — and expense_items.price is defined the
same way, so no conversion happens anywhere in between.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field


class DraftItemIn(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    name: str = Field(min_length=1, max_length=500)
    price: Decimal = Field(ge=0)
    quantity: Decimal | None = Field(default=None, gt=0)
    # The app's on-device (ML Kit) translation of `name`, if it made one.
    # Display only — never categorized. The catalog's own English wins over
    # it when stage 1/2 matches (migration 0012).
    name_en: str | None = Field(default=None, alias="nameEn", max_length=500)
    # True when the user typed or edited that English on the extraction
    # screen. Only a human's English is promoted to the shared catalog
    # (migration 0014) — a machine translation nobody looked at must not
    # become reference data every other account sees.
    name_en_edited: bool = Field(default=False, alias="nameEnEdited")

    # What the extraction model said this item is, forwarded from the engine
    # draft (engine/RECEIPT_API.md, "Categories: a fallback, not the
    # answer"). Used ONLY for items stages 1-4 leave unresolved, and only
    # when CATEGORIZE_WITH_ENGINE is on. `null` means the model declined,
    # which routes to user review. The engine nulls anything outside the
    # eight categories, and the pipeline checks again.
    category: str | None = Field(default=None, max_length=50)
    # Always null from the engine today — its subcategories are right about
    # 3 times in 4, and a wrong one would block the backend's own
    # subcategory classifier, which only runs on nulls.
    subcategory: str | None = Field(default=None, max_length=100)


class CategorizeRequest(BaseModel):
    """The user-confirmed extraction draft."""

    model_config = ConfigDict(populate_by_name=True)

    shop_name: str | None = Field(default=None, alias="shopName", max_length=500)
    shop_name_en: str | None = Field(default=None, alias="shopNameEn", max_length=500)
    receipt_date: date | None = Field(default=None, alias="receiptDate")
    currency: str = Field(default="THB", max_length=3)
    mode: str = Field(default="short", pattern="^(short|long)$")
    total_amount: Decimal | None = Field(default=None, alias="totalAmount", ge=0)

    # Lifted out of items[] and stored on the receipt (migration 0002). If the
    # engine leaves this null but emits a "vat"/"tax" row in items, the server
    # lifts it — see receipts.create_and_categorize.
    tax_amount: Decimal | None = Field(default=None, alias="taxAmount", ge=0)

    # As printed, before the engine spread it across item prices. Item prices
    # already carry the discount; this is kept for display and audit.
    basket_discount: Decimal | None = Field(default=None, alias="basketDiscount", ge=0)

    # A real receipt tops out well under 200 lines; the cap is against a
    # token holder posting tens of thousands of rows into one transaction.
    items: list[DraftItemIn] = Field(default_factory=list, max_length=500)

    # One entry per captured page, in capture order. Stored on receipt_images
    # so a misread can be traced back to the page it came from without
    # re-running OCR. At most the engine's page cap, each bounded — a page of
    # OCR is a few KB, not a megabyte.
    ocr_texts: list[Annotated[str, Field(max_length=50_000)]] = Field(
        default_factory=list, alias="ocrTexts", max_length=5
    )

    ocr_engine: str | None = Field(default="surya", alias="ocrEngine", max_length=50)


class CategoryOption(BaseModel):
    category: str
    subcategory: str | None = None


class CategorizedItemOut(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: str
    name: str
    # English rendering for display; null when neither the catalog nor the
    # app knew one. `name` stays what the receipt printed.
    name_en: str | None = Field(default=None, serialization_alias="nameEn")
    price: Decimal
    quantity: Decimal | None = None
    category: str | None = None
    subcategory: str | None = None
    # 1..6; 6 means the user must choose (or it was excluded as a tax line).
    pipeline_step: int | None = Field(default=None, serialization_alias="pipelineStep")
    pipeline_confidence: Decimal | None = Field(
        default=None, serialization_alias="pipelineConfidence"
    )
    matched_on: str | None = Field(default=None, serialization_alias="matchedOn")
    needs_review: bool = Field(default=False, serialization_alias="needsReview")
    is_user_corrected: bool = Field(default=False, serialization_alias="isUserCorrected")

    # This line may be the same purchase as another on the receipt, doubled by
    # an overlapping multi-photo capture, where the names match but the prices
    # disagree so neither copy can be deleted safely (migration 0010).
    is_duplicate_suspect: bool = Field(
        default=False, serialization_alias="isDuplicateSuspect"
    )

    # The next most likely categories after `category`, best first, for the
    # review screen to offer beside it. Empty for an item awaiting review.
    # Computed on read (pipeline.alternatives), never stored.
    category_alternatives: list[CategoryOption] = Field(
        default_factory=list, serialization_alias="categoryAlternatives"
    )


class ReceiptOut(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: str
    shop_name: str | None = Field(default=None, serialization_alias="shopName")
    shop_name_en: str | None = Field(default=None, serialization_alias="shopNameEn")
    receipt_date: date | None = Field(default=None, serialization_alias="receiptDate")
    total_amount: Decimal | None = Field(default=None, serialization_alias="totalAmount")
    tax_amount: Decimal | None = Field(default=None, serialization_alias="taxAmount")
    basket_discount: Decimal | None = Field(
        default=None, serialization_alias="basketDiscount"
    )
    currency: str = "THB"
    status: str
    mode: str
    created_at: datetime = Field(serialization_alias="createdAt")
    items: list[CategorizedItemOut] = Field(default_factory=list)

    # Convenience for the review screen: how many items still need a choice.
    items_needing_review: int = Field(
        default=0, serialization_alias="itemsNeedingReview"
    )
    # Σ(item prices) + tax − discount vs total_amount. Surfaces the same
    # mismatch the engine's reconcile() flags, after the user's edits.
    reconciles: bool | None = None


class ItemPatch(BaseModel):
    """A user override on the review screen."""

    model_config = ConfigDict(populate_by_name=True)

    category: str | None = None
    subcategory: str | None = None
    name: str | None = Field(default=None, min_length=1, max_length=500)
    # The user corrected the English on the review screen. Flows into
    # products.name_alt through the learning loop at confirm time.
    name_en: str | None = Field(default=None, alias="nameEn", min_length=1, max_length=500)
    price: Decimal | None = Field(default=None, ge=0)


class ConfirmRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    # Whether the user's manual category picks are written back to the
    # products table, so the same item is a stage-1 exact hit next time.
    # Default on: this learning loop is the main mechanism that reduces the
    # ~54% review rate over time.
    learn: bool = True


class ConfirmResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    receipt: ReceiptOut
    products_learned: int = Field(default=0, serialization_alias="productsLearned")
