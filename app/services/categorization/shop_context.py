"""Step 0 — categorize from the receipt's shop name.

A KFC receipt is food, all of it. A cinema receipt is entertainment. When the
merchant is unambiguous, the shop name settles items that no amount of
item-level matching would resolve — "Chix Parm Sandwich" is not in any
catalog, but the receipt it came from says KFC.

THE TRAP THIS AVOIDS
--------------------
The rule only holds for merchants that sell ONE kind of thing. It fails badly
for the shops people use most:

    7-Eleven   -> toothpaste, detergent, batteries AND food
    Big C      -> anything in a hypermarket
    Watsons    -> cosmetics, medicine, and snacks

`brands` files 7-Eleven and Big C under Food & Dining, which is correct for
matching those names inside an ITEM ("7-Eleven sandwich") and catastrophic as
a shop-level default — it would file your laundry detergent as dining.

So the allowlist below is keyed on `subcategory`, which already draws exactly
this line in the seeded data: 'Fast food' and 'Coffee & cafe' are safe,
'Convenience store' and 'Hypermarket' are not. A merchant whose subcategory
is not listed contributes nothing, and unknown subcategories fail closed.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from app.services.categorization import reference
from app.services.categorization.matcher import contains_token, normalize

logger = logging.getLogger(__name__)

# Subcategories where a single receipt reliably contains ONE category of
# spending. Anything absent from this set is treated as a mixed basket and
# never drives a shop-level default.
SINGLE_CATEGORY_SUBCATEGORIES: frozenset[str] = frozenset({
    # Food & Dining — you do not buy shampoo at a KFC.
    "Fast food",
    "Coffee & cafe",
    "Restaurants",
    "Bakery & desserts",
    # Transport — fares and fuel.
    "Public transit",
    "Ride-hailing",
    "Fuel & parking",
    # Entertainment.
    "Movies & cinema",
    "Streaming services",
    # Bills & Utilities — a utility bill is a utility bill.
    "Internet & phone",
    "Electricity",
    "Water",
    # Shopping — a clothing store sells clothes.
    "Clothing & shoes",
})

# Deliberately EXCLUDED, recorded so nobody "helpfully" adds them later:
#
#   Convenience store, Hypermarket   mixed baskets — the whole point
#   Retail                           70 brands, spans museums to convenience
#   Pharmacy & personal care         Boots/Watsons also sell food
#   Personal care, Drinks & beverages, Beauty & cosmetics
#                                    product brands, not shops
#   Food & Beverage                  includes supermarket delis
#   Entertainment, Travel & Hospitality
#                                    media companies and hotels; a hotel bill
#                                    is not reliably one category
EXCLUDED_SUBCATEGORIES_NOTE = "see module docstring"


# Shop-NAME patterns. Independent restaurants will never appear in a brand
# list — but their names say what they are. This implements the "Step 0
# enhancement" proposed in test/SESSION_PROGRESS.md open issue #5:
#
#   "when a receipt shop is clearly a restaurant (หมูกระทะ, ชาบู in
#    shop_name), items should default to Food & Dining"
#
# Only unambiguous trade words. A word that could name a retailer as easily
# as an eatery ("kitchen" — could be kitchenware; "market") is left out: the
# cost of a wrong receipt-level default is every item on that receipt.
SHOP_TYPE_PATTERNS: tuple[tuple[str, str], ...] = (
    # Thai — dish/format words that only ever name an eating place
    ("ร้านอาหาร", "Food & Dining"),   # "restaurant" literally
    ("หมูกระทะ", "Food & Dining"),    # moo kratha BBQ
    ("ชาบู", "Food & Dining"),        # shabu
    ("สุกี้", "Food & Dining"),       # suki
    ("หม่าล่า", "Food & Dining"),     # mala hotpot
    ("ก๋วยเตี๋ยว", "Food & Dining"),  # noodle shop
    ("ข้าวมันไก่", "Food & Dining"),
    ("ส้มตำ", "Food & Dining"),
    ("กาแฟ", "Food & Dining"),        # coffee
    ("เบเกอรี่", "Food & Dining"),    # bakery
    ("ร้านกาแฟ", "Food & Dining"),
    ("บุฟเฟ่ต์", "Food & Dining"),    # buffet
    # English / transliterated
    ("restaurant", "Food & Dining"),
    ("teahouse", "Food & Dining"),
    ("tea house", "Food & Dining"),
    ("coffee", "Food & Dining"),
    ("cafe", "Food & Dining"),
    ("café", "Food & Dining"),
    ("bakery", "Food & Dining"),
    ("bistro", "Food & Dining"),
    ("eatery", "Food & Dining"),
    ("skewer", "Food & Dining"),
    ("hotpot", "Food & Dining"),
    ("hot pot", "Food & Dining"),
    ("shabu", "Food & Dining"),
    ("ramen", "Food & Dining"),
    ("noodle", "Food & Dining"),
    ("buffet", "Food & Dining"),
    ("grill", "Food & Dining"),
    ("bbq", "Food & Dining"),
    ("steakhouse", "Food & Dining"),
    ("pizzeria", "Food & Dining"),
    ("dessert", "Food & Dining"),
    # Other unambiguous trades
    ("cinema", "Entertainment"),
    ("cineplex", "Entertainment"),
    ("โรงภาพยนตร์", "Entertainment"),
    ("pharmacy", "Health & Wellness"),
    ("ร้านขายยา", "Health & Wellness"),
    ("clinic", "Health & Wellness"),
    ("คลินิก", "Health & Wellness"),
    ("โรงพยาบาล", "Health & Wellness"),  # hospital
)


@dataclass(frozen=True)
class ShopContext:
    category: str
    subcategory: str | None
    matched_on: str
    """The brand/merchant name that matched, for display and audit."""


def resolve(shop_name: str | None) -> ShopContext | None:
    """Return the category implied by the shop name, or None.

    None means either "no merchant recognized" or "recognized, but it sells
    mixed baskets" — both mean the caller must not assume anything.
    """
    if not shop_name or not shop_name.strip():
        return None

    haystack = normalize(shop_name)
    cache = reference.get()

    best_token: str | None = None
    for token in cache.brand_tokens:
        if contains_token(haystack, token):
            # Longest match wins: "cafe amazon" should beat "amazon".
            if best_token is None or len(token) > len(best_token):
                best_token = token

    if best_token is None:
        # No known brand — try the trade words in the name itself.
        return _match_shop_type(haystack)

    brand = cache.brand_tokens[best_token]
    if brand.subcategory not in SINGLE_CATEGORY_SUBCATEGORIES:
        # Recognized but mixed-basket (7-Eleven, Big C, Watsons...) — or an
        # unknown subcategory, which fails closed on purpose.
        logger.debug(
            "shop %r matched %r but subcategory %r is not single-category",
            shop_name, brand.name, brand.subcategory,
        )
        # A mixed-basket brand is a definitive "no". Do NOT fall through to
        # the trade words: "Tops Food Hall" is a supermarket, and letting
        # "food" rescue it would reintroduce exactly the error the
        # subcategory allowlist exists to prevent.
        return None

    return ShopContext(
        category=brand.category,
        subcategory=brand.subcategory,
        matched_on=brand.name,
    )


def _match_shop_type(haystack: str) -> ShopContext | None:
    """Fall back to trade words in the shop name itself."""
    best: tuple[str, str] | None = None
    for pattern, category in SHOP_TYPE_PATTERNS:
        if contains_token(haystack, pattern):
            if best is None or len(pattern) > len(best[0]):
                best = (pattern, category)
    if best is None:
        return None
    return ShopContext(category=best[1], subcategory=None,
                       matched_on=f"shop name contains {best[0]!r}")
