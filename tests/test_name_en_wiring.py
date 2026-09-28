"""The English-name columns (migration 0012) reach the wire under the names
the Flutter client uses, and the pipeline only lends a catalog English name
when it is actually the same product.

Why: `nameEn` is optional everywhere, so a dropped alias or a serializer that
never reads the column produces a perfectly valid response with the field
quietly null — the app then falls back to on-device translation for every
item and the catalog cache is never used. Nothing errors.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from app.api.v1.endpoints.expenses import _out as expense_out
from app.api.v1.endpoints.receipts import _item_out
from app.schemas.expense import ExpensePatch, ManualExpenseIn
from app.schemas.receipt import CategorizeRequest, ItemPatch
from app.services.categorization import pipeline


# --- request side: camelCase in ---------------------------------------------

def test_categorize_request_accepts_name_en_and_shop_name_en():
    req = CategorizeRequest.model_validate({
        "shopName": "ร้านล่าติ",
        "shopNameEn": "Lati Restaurant",
        "items": [{"name": "ชานมไข่มุก", "price": "45.00", "nameEn": "Bubble milk tea"}],
    })
    assert req.shop_name_en == "Lati Restaurant"
    assert req.items[0].name_en == "Bubble milk tea"


def test_name_en_is_optional_everywhere():
    assert CategorizeRequest.model_validate({"items": [{"name": "x", "price": "1"}]}).items[0].name_en is None
    assert ItemPatch.model_validate({}).name_en is None
    assert ExpensePatch.model_validate({}).name_en is None
    assert ManualExpenseIn.model_validate({"name": "x", "price": "1", "category": "Groceries"}).name_en is None


def test_patch_schemas_read_camel_case():
    assert ItemPatch.model_validate({"nameEn": "Egg"}).name_en == "Egg"
    assert ExpensePatch.model_validate({"nameEn": "Egg"}).name_en == "Egg"


# --- response side: camelCase out --------------------------------------------

def _item_row(**overrides):
    row = {
        "id": "00000000-0000-0000-0000-000000000001",
        "name": "ไข่ไก่", "name_en": "Chicken egg", "price": Decimal("10"),
        "quantity": None, "category": "Groceries", "subcategory": None,
        "pipeline_step": 1, "pipeline_confidence": Decimal("0.95"),
        "matched_on": "ไข่ไก่", "is_user_corrected": False,
        "is_duplicate_suspect": False,
    }
    row.update(overrides)
    return row


def test_categorized_item_serializes_name_en():
    out = _item_out(_item_row()).model_dump(by_alias=True)
    assert out["nameEn"] == "Chicken egg"


def test_categorized_item_tolerates_rows_without_the_column():
    row = _item_row()
    del row["name_en"]
    assert _item_out(row).model_dump(by_alias=True)["nameEn"] is None


def test_expense_line_serializes_name_en_and_shop_name_en():
    row = {
        "id": "00000000-0000-0000-0000-000000000002",
        "name": "ไข่ไก่", "name_en": "Chicken egg", "price": Decimal("10"),
        "quantity": None, "category": "Groceries", "subcategory": None,
        "currency": "THB", "expense_date": date(2026, 9, 16),
        "pipeline_step": 1, "pipeline_confidence": Decimal("0.95"),
        "matched_on": None, "is_manual": False, "is_user_corrected": False,
        "receipt_id": None, "shop_name": "ร้านล่าติ", "shop_name_en": "Lati",
        "is_share": False, "created_at": datetime(2026, 9, 16, 12, 0),
    }
    out = expense_out(row).model_dump(by_alias=True)
    assert out["nameEn"] == "Chicken egg"
    assert out["shopNameEn"] == "Lati"


# --- pipeline: when a catalog English name may be lent ----------------------

def test_match_defaults_name_alt_to_none():
    m = pipeline.Match("x", None, None, 0.0, pipeline.STEP_REVIEW, "empty_name", None, True)
    assert m.name_alt is None


def test_fuzzy_name_alt_threshold_is_well_above_the_category_threshold():
    """A 0.40 hit files the item; only a near-identical one names it."""
    from app.core.config import Settings
    assert pipeline.FUZZY_NAME_ALT_MIN_SIMILARITY >= 0.85
    assert pipeline.FUZZY_NAME_ALT_MIN_SIMILARITY > Settings.model_fields["fuzzy_min_similarity"].default


# --- provenance: whose English is it? (migration 0014) ----------------------

def _draft(**kw):
    from app.schemas.receipt import DraftItemIn
    base = {"name": "ไข่ไก่", "price": "10.00"}
    base.update(kw)
    return DraftItemIn.model_validate(base)


def _match(name_alt=None):
    return pipeline.Match("ไข่ไก่", "Groceries", None, 0.9, 1,
                          "product_exact", None, False, name_alt=name_alt)


def test_a_user_edit_outranks_the_catalog():
    """They were looking at the receipt, and the catalog row may be exactly
    what they were correcting."""
    from app.repositories.receipts import _name_en_source
    item = _draft(nameEn="Chicken egg", nameEnEdited=True)
    assert _name_en_source(item, _match("ARO Egg"), {}) == "user"


def test_catalog_beats_a_machine_translation():
    from app.repositories.receipts import _name_en_source
    item = _draft(nameEn="phone guess")
    assert _name_en_source(item, _match("ARO Egg"), {"ไข่ไก่": "Azure egg"}) == "catalog"


def test_azure_beats_the_phone():
    from app.repositories.receipts import _name_en_source
    item = _draft(nameEn="Michaen, peeled")
    assert _name_en_source(item, _match(), {"ไข่ไก่": "Chicken egg"}) == "azure"


def test_the_phone_alone_is_device():
    from app.repositories.receipts import _name_en_source
    assert _name_en_source(_draft(nameEn="Chicken egg"), _match(), {}) == "device"


def test_no_english_at_all_is_null():
    from app.repositories.receipts import _name_en_source
    assert _name_en_source(_draft(), _match(), {}) is None


def test_edited_flag_defaults_off():
    """An older app build sends no flag, and its English must not be
    treated as approved."""
    assert _draft(nameEn="whatever").name_en_edited is False


def test_the_flag_is_read_from_camel_case():
    assert _draft(nameEn="x", nameEnEdited=True).name_en_edited is True
