"""Stage 5 by the joint model's category, and what happens when it declines.

The joint extraction model writes a category for each item while it reads
the receipt (engine/RECEIPT_API.md, "Categories: a fallback, not the
answer"), so the label arrives in the draft and costs no second call. The
backend uses it only where its own lookups found nothing.

The rule these tests exist to protect: turning CATEGORIZE_WITH_ENGINE on can
ADD coverage but never remove it. A null category, one outside the eight, or
the flag being off must land on exactly what the pipeline would have done
without the model.

Stages 1-4 and the classifier are stubbed — they have their own tests, and
what is under test here is the routing between them.
"""

from __future__ import annotations

import pytest

from app.core.config import get_settings
from app.services.categorization import classifier, pipeline
from app.services.categorization.pipeline import Match


@pytest.fixture(autouse=True)
def stub_stages(monkeypatch):
    """Nothing matches at stages 1-4 unless a test says so; the classifier
    declines; no subcategory inference. A clean floor to route against."""
    async def no_lookup(name, raw_name, user_id):
        return None

    monkeypatch.setattr(pipeline, "_stages_1_to_4", no_lookup)
    monkeypatch.setattr(pipeline, "_stage_5_classifier", lambda name, raw: None)
    monkeypatch.setattr(classifier, "predict_subcategory", lambda c, n: None)


@pytest.fixture
def flag_on(monkeypatch):
    monkeypatch.setattr(get_settings(), "categorize_with_engine", True)


def draft(name, category=None, subcategory=None, name_en=None):
    return {"name": name, "name_en": name_en,
            "category": category, "subcategory": subcategory}


ITEMS = [draft("ชีสโรลไส้กรอก", "Groceries", name_en="Sausage cheese roll"),
         draft("น้ำแข็ง", "Food & Dining")]


async def test_the_models_category_is_used(flag_on):
    out = await pipeline.categorize_batch(ITEMS, None, "u")
    assert [m.category for m in out] == ["Groceries", "Food & Dining"]
    assert all(m.step == 5 and m.method == "qwen_joint" for m in out)
    assert all(not m.needs_review for m in out)


async def test_null_category_is_a_decline(flag_on):
    """The model saying "I could not identify this" routes to user review."""
    out = await pipeline.categorize_batch([draft("???")], None, "u")
    assert out[0].category is None and out[0].needs_review and out[0].step == 6


async def test_category_outside_the_taxonomy_is_refused(flag_on):
    out = await pipeline.categorize_batch(
        [draft("x", "Snacks"), draft("y", "Groceries")], None, "u")
    assert out[0].category is None and out[0].needs_review
    assert out[1].category == "Groceries"


async def test_classifier_still_answers_what_the_model_declined(flag_on, monkeypatch):
    """The floor under the model: enabling it never loses coverage."""
    monkeypatch.setattr(
        pipeline, "_stage_5_classifier",
        lambda name, raw: Match(raw, "Shopping", None, 0.95, 5, "ml_ngram_nb", None, False),
    )
    out = await pipeline.categorize_batch([draft("x")], None, "u")
    assert out[0].category == "Shopping" and out[0].method == "ml_ngram_nb"


async def test_lookups_win_over_the_model(flag_on, monkeypatch):
    """Stages 1-4 know this user's own corrections; the model does not."""
    async def exact(name, raw_name, user_id):
        return Match(raw_name, "Health & Wellness", "Personal care", 0.95, 1,
                     "product_exact", raw_name, False)

    monkeypatch.setattr(pipeline, "_stages_1_to_4", exact)
    out = await pipeline.categorize_batch(ITEMS, None, "u")
    assert all(m.step == 1 and m.category == "Health & Wellness" for m in out)


async def test_flag_off_ignores_the_models_category(monkeypatch):
    monkeypatch.setattr(get_settings(), "categorize_with_engine", False)
    out = await pipeline.categorize_batch(ITEMS, None, "u")
    assert all(m.category is None and m.needs_review for m in out)


async def test_tax_lines_are_excluded_whatever_the_model_said(flag_on):
    out = await pipeline.categorize_batch(
        [draft("VAT 7%", "Groceries"), draft("x", "Groceries")], None, "u")
    assert out[0].method == "tax_line_excluded"
    assert out[0].category is None and not out[0].needs_review
    assert out[1].category == "Groceries"


async def test_empty_name_goes_to_review(flag_on):
    out = await pipeline.categorize_batch([draft("   ", "Groceries")], None, "u")
    assert out[0].method == "empty_name" and out[0].needs_review


async def test_subcategory_inference_runs_after_the_model(flag_on, monkeypatch):
    """The engine sends subcategory null on purpose, so the backend's own
    classifier is what fills it — exactly as it does for stages 1-4."""
    monkeypatch.setattr(classifier, "predict_subcategory",
                        lambda cat, name: "Snacks & sweets")
    out = await pipeline.categorize_batch(ITEMS, None, "u")
    assert all(m.subcategory == "Snacks & sweets" for m in out)


async def test_a_subcategory_from_the_model_is_not_overwritten(flag_on, monkeypatch):
    """If a future checkpoint does send one, it is a recorded answer and the
    inference must not replace it."""
    monkeypatch.setattr(classifier, "predict_subcategory", lambda cat, name: "Other")
    out = await pipeline.categorize_batch(
        [draft("x", "Groceries", "Dairy & eggs")], None, "u")
    assert out[0].subcategory == "Dairy & eggs"


async def test_shop_context_still_rescues_a_declined_item(flag_on):
    from app.services.categorization.shop_context import ShopContext
    shop = ShopContext(category="Food & Dining", subcategory="Restaurants",
                       matched_on="Suki Teenoi")
    out = await pipeline.categorize_batch([draft("x")], shop, "u")
    assert out[0].category == "Food & Dining" and out[0].step == 0
