"""The review screen's alternatives: the next most likely categories after the
one an item got, offered beside it, dimmed, one tap away.

The dangerous directions are offering noise as if it were a suggestion,
offering the item's own category again, offering a subcategory the app has
no such option for, and leaking the classifier's scores, which are a margin
and not a probability. The classifier is a stub with fixed scores, so each
rule is checked exactly; `rank` itself is tested on a tiny trained model.
"""

from __future__ import annotations

import pytest

from app.api.v1.endpoints import receipts
from app.services.categorization import classifier, pipeline
from app.services.categorization.classifier import NgramNaiveBayes


class StubModel:
    def __init__(self, ranked: list[tuple[str, float]]):
        self.ranked = ranked

    def rank(self, text: str) -> list[tuple[str, float]]:
        return self.ranked


@pytest.fixture
def ranked(monkeypatch):
    """Set the classifier's ranking for the next call."""
    model = StubModel([])
    monkeypatch.setattr(classifier, "get", lambda: model)
    monkeypatch.setattr(classifier, "predict_subcategory", lambda c, n: None)

    def set_ranking(*pairs: tuple[str, float]) -> None:
        model.ranked = list(pairs)

    return set_ranking


def categories(alts: list[dict]) -> list[str]:
    return [a["category"] for a in alts]


# --- rank() ------------------------------------------------------------------

CORPUS = (
    [("fried chicken rice", "Food & Dining", 1.0)] * 400
    + [("chicken breast fresh pack", "Groceries", 1.0)] * 400
    + [("chicken toy squeaky", "Shopping", 1.0)] * 400
)


def test_rank_orders_every_class_and_agrees_with_predict():
    model = NgramNaiveBayes().fit(CORPUS)
    ranked = model.rank("fried chicken")
    assert ranked[0][0] == "Food & Dining"
    assert sorted(c for c, _ in ranked) == sorted(model.classes)
    assert [s for _, s in ranked] == sorted((s for _, s in ranked), reverse=True)
    assert model.predict("fried chicken") == ranked[0]


def test_an_untrained_model_ranks_nothing():
    assert NgramNaiveBayes().rank("anything") == []


# --- alternatives() ----------------------------------------------------------

def test_the_real_mix_up_is_offered(ranked):
    """Garlic filed as Groceries, which the classifier reads as Food & Dining
    — the confusion that dominated the joint model's real-receipt errors."""
    ranked(("Food & Dining", 0.97), ("Groceries", 0.02), ("Shopping", 0.01))
    assert categories(pipeline.alternatives("Groceries", "กระเทียม")) == ["Food & Dining"]


def test_below_the_threshold_nothing_is_offered(ranked):
    """A shrimp curry: Food & Dining 0.89, then Education 0.11 and zeros.
    Nothing there is a suggestion, so the row keeps its single badge."""
    ranked(("Food & Dining", 0.89), ("Education", 0.108), ("Groceries", 0.001))
    assert pipeline.alternatives("Food & Dining", "กุ้ง แพนง") == []


@pytest.mark.parametrize("noise", ["Education", "Transport", "Entertainment",
                                   "Bills & Utilities"])
def test_thinly_trained_categories_are_never_offered_however_confident(ranked, noise):
    """Measured on real names: a hoodie as Education 0.88, cargo pants as
    Transport 0.68, an electricity bill as Entertainment 0.79."""
    ranked((noise, 0.88), ("Shopping", 0.10))
    assert pipeline.alternatives("Shopping", "DRY-EX hoodie") == []


def test_the_items_own_category_is_never_offered_again(ranked):
    ranked(("Groceries", 0.60), ("Food & Dining", 0.40))
    assert categories(pipeline.alternatives("Groceries", "x")) == ["Food & Dining"]


def test_at_most_two_best_first(ranked):
    ranked(("Health & Wellness", 0.40), ("Groceries", 0.30),
           ("Food & Dining", 0.28), ("Shopping", 0.26))
    assert categories(pipeline.alternatives("Shopping", "x")) == \
        ["Health & Wellness", "Groceries"]


def test_the_threshold_is_inclusive(ranked):
    ranked(("Food & Dining", pipeline.ALTERNATIVE_MIN_SCORE))
    assert categories(pipeline.alternatives("Groceries", "x")) == ["Food & Dining"]


def test_scores_are_not_exposed(ranked):
    ranked(("Food & Dining", 0.9), ("Shopping", 0.5))
    for alt in pipeline.alternatives("Groceries", "x"):
        assert set(alt) == {"category", "subcategory"}


def test_an_off_list_subcategory_is_dropped(ranked, monkeypatch):
    """The subcategory model learns from catalogue rows, some of which pair a
    category with another category's subcategory. It must not be offered."""
    ranked(("Food & Dining", 0.9), ("Groceries", 0.5))
    monkeypatch.setattr(classifier, "predict_subcategory",
                        lambda c, n: "Snacks & sweets" if c == "Food & Dining"
                        else "Fresh produce")
    alts = {a["category"]: a["subcategory"]
            for a in pipeline.alternatives("Shopping", "x")}
    assert alts == {"Food & Dining": None, "Groceries": "Fresh produce"}


def test_an_empty_name_has_no_alternatives(ranked):
    ranked(("Food & Dining", 0.9))
    assert pipeline.alternatives("Groceries", "   ") == []


# --- the review response -------------------------------------------------------

def row(**overrides) -> dict:
    base = {
        "id": "00000000-0000-0000-0000-000000000001", "name": "กระเทียม",
        "name_en": None, "price": 89, "quantity": None,
        "category": "Groceries", "subcategory": "Fresh produce",
        "pipeline_step": 4, "pipeline_confidence": 0.8, "matched_on": "x",
        "is_user_corrected": False, "is_duplicate_suspect": False,
    }
    base.update(overrides)
    return base


def test_the_review_response_carries_them(ranked):
    ranked(("Food & Dining", 0.97))
    out = receipts._item_out(row()).model_dump(by_alias=True)
    assert out["categoryAlternatives"] == [
        {"category": "Food & Dining", "subcategory": None}]


def test_an_item_awaiting_review_gets_none(ranked):
    """Agreed scope: suggestions only beside an answer the pipeline gave.
    'Needs your input' keeps the full picker."""
    ranked(("Food & Dining", 0.97))
    out = receipts._item_out(row(category=None, subcategory=None, pipeline_step=6))
    assert out.category_alternatives == []
