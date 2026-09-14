"""Stage 5 — the character n-gram Naive Bayes classifier.

The dangerous direction here is the same as stage 0's: over-firing. A wrong
category is *silent* — it lands in the user's spending totals looking exactly
like a correct one — while a declined item merely costs a tap on the review
screen. So most of these tests assert that the stage keeps its mouth shut.
"""

from __future__ import annotations

import pytest

from app.services.categorization import classifier
from app.services.categorization.classifier import NgramNaiveBayes, _grams


class TestFeatures:
    def test_ngrams_need_no_word_boundaries(self):
        """The reason this is character-based: Thai has no spaces, so any
        word-level featuriser is wrong before it starts."""
        grams = _grams("ข้าวผัด")
        assert grams
        assert all(2 <= len(g) <= 4 for g in grams)

    def test_sentinels_distinguish_prefix_from_middle(self):
        assert any(g.startswith("«") for g in _grams("abc"))
        assert any(g.endswith("»") for g in _grams("abc"))

    def test_empty_name_yields_no_prediction(self):
        assert NgramNaiveBayes().predict("") == (None, 0.0)


class TestSafety:
    def test_untrained_model_declines(self):
        """A model that never loaded must not answer. If the database is
        unreachable at startup the stage has to be inert, not confident."""
        assert NgramNaiveBayes().predict("anything") == (None, 0.0)

    def test_small_classes_are_not_predictable(self):
        """A category with a handful of rows produces confident nonsense —
        it returned 'Bills & Utilities' for a sandwich before this rule."""
        samples = [("chicken rice", "Food & Dining", 1.0)] * 400
        samples += [("electricity bill", "Bills & Utilities", 1.0)] * 5
        m = NgramNaiveBayes().fit(samples)
        assert "Bills & Utilities" not in m.classes
        assert "Food & Dining" in m.classes

    def test_confidence_threshold_is_conservative(self):
        """Measured on real receipts: 0.90 held precision at 100%, 0.80 fell
        to 75%, 0.70 to 64%. Lowering this trades silent errors for coverage."""
        assert classifier.MIN_CONFIDENCE >= 0.90

    def test_pipeline_only_accepts_above_the_threshold(self):
        import inspect

        from app.services.categorization import pipeline

        # The whole module, not one function: the stage logic moved behind a
        # wrapper when the subcategory fallback was added, and this assertion
        # is about the rule existing, not about where it lives.
        src = inspect.getsource(pipeline)
        assert "confidence >= classifier.MIN_CONFIDENCE" in src


@pytest.fixture(scope="module")
def model():
    food = [
        "ข้าวผัดหมู", "ข้าวมันไก่", "ข้าวสวย", "ข้าวโพด", "ก๋วยเตี๋ยว",
        "ขนมปัง", "ขนมจีบ", "นมสด", "ชาไทย", "กาแฟเย็น", "แซนวิช",
        "โอนิกิริ", "ซูชิ", "สาหร่าย", "ไก่ทอด", "หมูปิ้ง",
    ]
    shopping = [
        "เสื้อยืด", "กางเกงยีนส์", "ถุงเท้า", "รองเท้าผ้าใบ", "หมวก",
        "กระเป๋า", "เข็มขัด", "ผ้าพันคอ", "เสื้อเชิ้ต", "กระโปรง",
        "ชุดนอน", "ถุงมือ", "เนคไท", "เสื้อกันหนาว", "ผ้าเช็ดตัว",
        "รองเท้าแตะ",
    ]
    samples = [(t, "Food & Dining", 1.0) for t in food * 40]
    samples += [(t, "Shopping", 1.0) for t in shopping * 40]
    return NgramNaiveBayes().fit(samples)


class TestLearning:
    def test_learns_a_class(self, model):
        assert model.trained
        assert set(model.classes) == {"Food & Dining", "Shopping"}

    def test_generalises(self, model):
        """`ข้าวผัดกุ้ง` is not in the training set, but shares n-grams with
        several dishes that are."""
        cat, conf = model.predict("ข้าวผัดกุ้ง")
        assert cat == "Food & Dining"
        assert conf > 0.5

    def test_separates_the_two_classes(self, model):
        assert model.predict("รองเท้าหนัง")[0] == "Shopping"
        assert model.predict("ก๋วยเตี๋ยวหมู")[0] == "Food & Dining"


class TestTrainingData:
    def test_trains_from_the_catalog_not_a_pickle(self):
        """Trained at startup from products + keywords, so it can never drift
        out of step with the tables stages 1-4 match against — and the
        learning loop's new rows are picked up on the next restart."""
        import inspect

        src = inspect.getsource(classifier.load)
        assert "from products" in src
        assert "from keywords" in src

    def test_long_names_are_also_trained_truncated(self):
        """Catalog titles average 48 chars, a till prints ~19. Training only
        on full titles teaches e-commerce prose rather than receipts."""
        import inspect

        src = inspect.getsource(classifier.load)
        assert "TRUNCATE_OVER" in src and "TRUNCATE_TO" in src
