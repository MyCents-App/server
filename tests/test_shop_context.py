"""Step 0 — shop-name context.

The dangerous direction here is over-firing: a wrong receipt-level default
mislabels EVERY item on that receipt, so most of these tests assert that it
declines to answer.

Brand resolution needs the reference cache (a database); the trade-word
patterns are pure string logic and always run.
"""

from __future__ import annotations

import pytest

from app.services.categorization import shop_context
from app.services.categorization.matcher import normalize
from app.services.categorization.reference import BrandEntry, ReferenceCache


@pytest.fixture
def cache(monkeypatch):
    """A minimal stand-in for the loaded reference cache."""
    entries = {
        "kfc": BrandEntry("KFC", "Food & Dining", "Fast food"),
        "เคเอฟซี": BrandEntry("KFC", "Food & Dining", "Fast food"),
        "starbucks": BrandEntry("Starbucks", "Food & Dining", "Coffee & cafe"),
        "major cineplex": BrandEntry("Major Cineplex", "Entertainment", "Movies & cinema"),
        "bts": BrandEntry("BTS", "Transport", "Public transit"),
        "uniqlo": BrandEntry("Uniqlo", "Shopping", "Clothing & shoes"),
        # Mixed baskets — filed under Food & Dining in the seed data, which is
        # right for item matching and must NOT drive a shop-level default.
        "7-eleven": BrandEntry("7-Eleven", "Food & Dining", "Convenience store"),
        "big c": BrandEntry("Big C", "Food & Dining", "Hypermarket"),
        "watsons": BrandEntry("Watsons", "Health & Wellness", "Pharmacy & personal care"),
        "tops food hall": BrandEntry("Tops Food Hall", "Food & Dining", "Food & Beverage"),
    }
    fake = ReferenceCache(brand_tokens=entries, keywords=[], loaded=True)
    monkeypatch.setattr(shop_context.reference, "get", lambda: fake)
    return fake


class TestSingleCategoryMerchants:
    @pytest.mark.parametrize(
        "shop,expected",
        [
            ("KFC", "Food & Dining"),
            ("เคเอฟซี", "Food & Dining"),          # Thai alias
            ("KFC Siam Paragon", "Food & Dining"),  # branch suffix
            ("Starbucks Coffee", "Food & Dining"),
            ("Major Cineplex", "Entertainment"),
            ("BTS Skytrain", "Transport"),
            ("Uniqlo", "Shopping"),
        ],
    )
    def test_resolves(self, cache, shop, expected):
        ctx = shop_context.resolve(shop)
        assert ctx is not None and ctx.category == expected


class TestMixedBasketsMustNotResolve:
    """The core safety property. A 7-Eleven basket holds detergent and
    sandwiches; defaulting the receipt to Food & Dining would file household
    goods as dining."""

    @pytest.mark.parametrize(
        "shop", ["7-Eleven", "7-ELEVEN Sukhumvit", "Big C Supercenter", "Watsons"]
    )
    def test_declines(self, cache, shop):
        assert shop_context.resolve(shop) is None

    def test_mixed_brand_does_not_fall_through_to_trade_words(self, cache):
        """'Tops Food Hall' is a supermarket. It contains 'food', but the
        brand match must be a definitive no — not a hand-off to the pattern
        list that would rescue it via that word."""
        assert shop_context.resolve("Tops Food Hall") is None


class TestTradeWords:
    """Independent restaurants are never in a brand list, but their names
    say what they are (SESSION_PROGRESS.md open issue #5)."""

    @pytest.mark.parametrize(
        "shop",
        [
            "ร้านอาหารสุกี้ตี๋น้อย",
            "หมูกระทะเฮียเบิร์ด",
            "เจริญสิริ หม่าล่าทั่ง",
            "Retro Teahouse",
            "King Kong Skewer",
            "Somchai Noodle House",
            "The Grill House",
        ],
    )
    def test_restaurant_names_resolve_to_food(self, cache, shop):
        ctx = shop_context.resolve(shop)
        assert ctx is not None and ctx.category == "Food & Dining"

    def test_clinic_resolves_to_health(self, cache):
        ctx = shop_context.resolve("Bangkok Dental Clinic")
        assert ctx is not None and ctx.category == "Health & Wellness"

    @pytest.mark.parametrize(
        "shop", ["Somchai Trading Co.", "ABC Company Limited", "TSB-GO", "MIXUE", ""]
    )
    def test_unknown_shops_decline(self, cache, shop):
        # Failing closed is correct: no signal is better than a wrong one
        # applied to every item on the receipt.
        assert shop_context.resolve(shop) is None

    def test_none_shop_name(self, cache):
        assert shop_context.resolve(None) is None


class TestPatternHygiene:
    def test_patterns_are_normalized(self):
        """Patterns are compared against normalize()d text, so any pattern
        that is not already lowercase/collapsed could never match."""
        for pattern, _ in shop_context.SHOP_TYPE_PATTERNS:
            assert pattern == normalize(pattern), f"{pattern!r} is not normalized"

    def test_pattern_categories_are_valid(self):
        from app.services.categorization.pipeline import CATEGORIES
        for _, category in shop_context.SHOP_TYPE_PATTERNS:
            assert category in CATEGORIES

    def test_no_mixed_basket_subcategories_leaked_into_allowlist(self):
        forbidden = {"Convenience store", "Hypermarket", "Retail",
                     "Pharmacy & personal care", "Food & Beverage"}
        assert not (shop_context.SINGLE_CATEGORY_SUBCATEGORIES & forbidden)
