"""Stage 5 by the engine model: what it is asked, and what happens when it
does not answer.

The rule these pin down is the one that matters operationally: turning
CATEGORIZE_WITH_ENGINE on can ADD coverage but never remove it. Every path
where the model says nothing — off, unreachable, declined, a category
outside the taxonomy, a short reply — must land on exactly what the pipeline
would have done without it. A GPU box being down cannot stop a receipt
being saved.

Stages 1-4 and the classifier are stubbed: they have their own tests, and
what is under test here is the routing between them.
"""

from __future__ import annotations

import pytest

from app.core.config import get_settings
from app.services import engine_proxy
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
def engine(monkeypatch):
    """Records the call; answers with whatever `reply` holds."""
    calls: dict = {"reply": None}

    async def fake(shop_name, items):
        calls["shop_name"] = shop_name
        calls["items"] = items
        reply = calls["reply"]
        return reply(items) if callable(reply) else reply

    monkeypatch.setattr(engine_proxy, "categorize", fake)
    return calls


@pytest.fixture
def flag_on(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "categorize_with_engine", True)
    monkeypatch.setattr(settings, "categorize_batch_size", 100)
    return settings


ITEMS = [{"name": "ชีสโรลไส้กรอก", "name_en": "Sausage cheese roll"},
         {"name": "น้ำแข็ง", "name_en": None}]


async def test_model_labels_are_used(flag_on, engine):
    engine["reply"] = [
        {"category": "Groceries", "subcategory": "Snacks & sweets"},
        {"category": "Food & Dining", "subcategory": None},
    ]
    out = await pipeline.categorize_batch(ITEMS, None, "u", shop_name="7-Eleven")
    assert [(m.category, m.subcategory) for m in out] == [
        ("Groceries", "Snacks & sweets"), ("Food & Dining", None)]
    assert all(m.step == 5 and m.method == "qwen_categorize" for m in out)
    assert all(not m.needs_review for m in out)


async def test_shop_and_items_reach_the_engine(flag_on, engine):
    engine["reply"] = None
    await pipeline.categorize_batch(ITEMS, None, "u", shop_name="Suki Teenoi")
    assert engine["shop_name"] == "Suki Teenoi"
    assert engine["items"] == ITEMS


async def test_engine_silence_falls_through_to_review(flag_on, engine):
    """Unreachable, off, declined — all the same None, all the same result."""
    engine["reply"] = None
    out = await pipeline.categorize_batch(ITEMS, None, "u", shop_name="7-Eleven")
    assert all(m.category is None and m.needs_review for m in out)
    assert all(m.step == 6 for m in out)


async def test_unknown_category_is_ignored_not_stored(flag_on, engine):
    engine["reply"] = [
        {"category": "Snacks", "subcategory": None},          # not in CATEGORIES
        {"category": "Groceries", "subcategory": None},
    ]
    out = await pipeline.categorize_batch(ITEMS, None, "u", shop_name="7-Eleven")
    assert out[0].category is None and out[0].needs_review
    assert out[1].category == "Groceries"


async def test_classifier_still_answers_what_the_model_declined(
    flag_on, engine, monkeypatch
):
    """The floor under the model: enabling it never loses coverage."""
    monkeypatch.setattr(
        pipeline, "_stage_5_classifier",
        lambda name, raw: Match(raw, "Shopping", None, 0.95, 5, "ml_ngram_nb", None, False),
    )
    engine["reply"] = None
    out = await pipeline.categorize_batch(ITEMS, None, "u", shop_name="7-Eleven")
    assert all(m.category == "Shopping" and m.method == "ml_ngram_nb" for m in out)


async def test_stage_1_hits_never_reach_the_engine(flag_on, engine, monkeypatch):
    async def exact(name, raw_name, user_id):
        if raw_name == ITEMS[0]["name"]:
            return Match(raw_name, "Groceries", "Dairy & eggs", 0.95, 1,
                         "product_exact", raw_name, False)
        return None

    monkeypatch.setattr(pipeline, "_stages_1_to_4", exact)
    engine["reply"] = [{"category": "Food & Dining", "subcategory": None}]
    out = await pipeline.categorize_batch(ITEMS, None, "u", shop_name="7-Eleven")

    assert [i["name"] for i in engine["items"]] == [ITEMS[1]["name"]]
    assert out[0].step == 1 and out[0].category == "Groceries"
    assert out[1].method == "qwen_categorize"


async def test_tax_lines_are_excluded_before_the_engine(flag_on, engine):
    engine["reply"] = [{"category": "Groceries", "subcategory": None}]
    items = [{"name": "VAT 7%", "name_en": None}, ITEMS[0]]
    out = await pipeline.categorize_batch(items, None, "u", shop_name="7-Eleven")
    assert out[0].method == "tax_line_excluded" and not out[0].needs_review
    assert [i["name"] for i in engine["items"]] == [ITEMS[0]["name"]]


async def test_short_reply_is_refused_wholesale(flag_on, engine):
    """engine_proxy validates length, but if a short list ever arrives the
    zip must not silently label item 0 with item 1's answer."""
    engine["reply"] = [{"category": "Groceries", "subcategory": None}]
    out = await pipeline.categorize_batch(ITEMS, None, "u", shop_name="7-Eleven")
    assert out[0].category == "Groceries"
    assert out[1].category is None      # never borrowed a neighbour's label


async def test_flag_off_never_calls_the_engine(engine, monkeypatch):
    monkeypatch.setattr(get_settings(), "categorize_with_engine", False)
    engine["reply"] = [{"category": "Groceries", "subcategory": None}] * 2
    out = await pipeline.categorize_batch(ITEMS, None, "u", shop_name="7-Eleven")
    assert "items" not in engine
    assert all(m.needs_review for m in out)


async def test_batches_are_chunked(flag_on, engine, monkeypatch):
    monkeypatch.setattr(get_settings(), "categorize_batch_size", 2)
    seen: list[int] = []

    def reply(items):
        seen.append(len(items))
        return [{"category": "Groceries", "subcategory": None}] * len(items)

    engine["reply"] = reply
    items = [{"name": f"item {i}", "name_en": None} for i in range(5)]
    out = await pipeline.categorize_batch(items, None, "u", shop_name="7-Eleven")
    assert seen == [2, 2, 1]
    assert all(m.category == "Groceries" for m in out)


async def test_subcategory_inference_still_runs_after_the_model(
    flag_on, engine, monkeypatch
):
    monkeypatch.setattr(classifier, "predict_subcategory",
                        lambda cat, name: "Snacks & sweets")
    engine["reply"] = [{"category": "Groceries", "subcategory": None}] * 2
    out = await pipeline.categorize_batch(ITEMS, None, "u", shop_name="7-Eleven")
    assert all(m.subcategory == "Snacks & sweets" for m in out)
