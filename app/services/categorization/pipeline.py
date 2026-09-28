"""The MyCents categorization pipeline — 6 sequential stages, first hit wins.

Ported from test/backend/categorizer.py. The stage order, the confidence
values and the needs_review semantics are unchanged; what changed is where
the reference data comes from (Postgres, not JSON files on disk) and, for
stages 1-2, where the matching happens (SQL, not Python).

  1  product exact match      0.95   indexed lookup on lower(name)/lower(name_alt)
  2  product fuzzy match      0.80   pg_trgm similarity, threshold below
  3  brand / merchant lookup  0.80   in-memory, Thai-aware substring
  4  keyword match          weight   in-memory, weight >= 0.70
  5  ML classifier          margin   char n-gram Naive Bayes over the same
                                     catalog; declines below 0.90
  6  user review               --    the fallback; the user's pick is written
                                     back as a product, so the same item is a
                                     stage-1 hit next time (the learning loop)

Stage 5 was a stub until the catalog itself was recognised as the labelled
data it needed: `products` and `keywords` already carry a category, so no new
annotation was required. It is deliberately conservative — it answers only
when confident and otherwise defers to stage 6, because a wrong category is
invisible to the user while a deferred one only costs a tap. See
classifier.py.
"""

from __future__ import annotations

from dataclasses import dataclass, asdict

from app.core.config import get_settings
from app.db import session
from app.services import engine_proxy
from app.services.categorization import classifier, reference, shop_context
from app.services.categorization.matcher import (
    contains_brand_token,
    contains_token,
    is_tax_line,
    normalize,
)

CATEGORIES = [
    "Food & Dining",
    "Groceries",
    "Transport",
    "Shopping",
    "Health & Wellness",
    "Bills & Utilities",
    "Entertainment",
    "Education",
]

STEP_EXACT, STEP_FUZZY, STEP_BRAND, STEP_KEYWORD, STEP_ML, STEP_REVIEW = 1, 2, 3, 4, 5, 6
# Receipt-level signal. Numbered 0 (the thesis's name for it) but APPLIED
# LAST, as a fallback — see categorize_one.
STEP_SHOP = 0


@dataclass
class Match:
    item_name: str
    category: str | None
    subcategory: str | None
    confidence: float
    step: int
    method: str
    matched_on: str | None
    needs_review: bool
    # The catalog's English name when stage 1/2 matched a product row, else
    # None. Display only — carried to expense_items.name_en (migration 0012);
    # no stage matches on it beyond the lower(name_alt) lookup stage 1 always
    # did.
    name_alt: str | None = None

    def as_dict(self) -> dict:
        return asdict(self)


# A user_added row is one account's opinion until a second account agrees
# (migration 0013): served to its adder always, to others once confirmed
# twice. $2 is the caller's uid, or NULL for a trusted-rows-only lookup.
_TRUSTED = """
   and (source <> 'user_added'
        or added_by = $2
        or cardinality(confirmed_by) >= 2)
"""

_EXACT_SQL = f"""
select name, name_alt, category, subcategory
  from products
 where (lower(name) = $1 or lower(name_alt) = $1)
{_TRUSTED}
 order by (source <> 'user_added') desc
 limit 1;
"""

# A fuzzy hit is trusted for its CATEGORY down to fuzzy_min_similarity, but
# its English name is a different product's name unless the strings are
# nearly the same. "Coffee" -> "Mocha Coffee 4 Pound" (sim 0.33) files the
# item correctly and would translate it wrongly. Only OCR-noise-level
# differences carry the name across.
FUZZY_NAME_ALT_MIN_SIMILARITY = 0.85

# `name % $1` uses the trigram GIN index; similarity() then ranks. The
# threshold is applied in Python against the returned score rather than by
# `%` alone, because pg_trgm.similarity_threshold is session state and this
# keeps the decision explicit and testable.
_FUZZY_SQL = f"""
select name, name_alt, category, subcategory, similarity(name, $1) as sim
  from products
 where name % $1
{_TRUSTED}
 order by sim desc
 limit 1;
"""


async def _exact(name: str, user_id: str | None) -> Match | None:
    row = await session.fetch_one(_EXACT_SQL, name, user_id)
    if not row:
        return None
    return Match(
        item_name=name,
        category=row["category"],
        subcategory=row["subcategory"],
        confidence=0.95,
        step=STEP_EXACT,
        method="product_exact",
        matched_on=row["name"],
        needs_review=False,
        name_alt=row["name_alt"],
    )


async def _fuzzy(name: str, user_id: str | None) -> Match | None:
    threshold = get_settings().fuzzy_min_similarity
    row = await session.fetch_one(_FUZZY_SQL, name, user_id)
    if not row or float(row["sim"]) < threshold:
        return None
    return Match(
        item_name=name,
        category=row["category"],
        subcategory=row["subcategory"],
        confidence=0.80,
        step=STEP_FUZZY,
        method="product_fuzzy",
        matched_on=f"{row['name']} ({float(row['sim']):.2f})",
        needs_review=False,
        name_alt=(row["name_alt"]
                  if float(row["sim"]) >= FUZZY_NAME_ALT_MIN_SIMILARITY else None),
    )


def _brand(name: str, raw: str = "") -> Match | None:
    cache = reference.get()
    best_token: str | None = None
    for token in cache.brand_tokens:
        # contains_brand_token, not contains_token: a till welds the brand to
        # the next word (`NiveaBodysePdrn3`), and the plain boundary rule
        # cannot see it. Brands only — a keyword is an ordinary word and would
        # not survive the same relaxation.
        if contains_brand_token(name, token, raw):
            # Longest matching token wins: "café amazon" beats "amazon".
            if best_token is None or len(token) > len(best_token):
                best_token = token
    if best_token is None:
        return None
    brand = cache.brand_tokens[best_token]
    return Match(
        item_name=name,
        category=brand.category,
        subcategory=brand.subcategory,
        confidence=0.80,
        step=STEP_BRAND,
        method="brand_match",
        matched_on=brand.name,
        needs_review=False,
    )


def _keyword(name: str) -> Match | None:
    cache = reference.get()
    # Pre-sorted by (weight desc, length desc), so the first hit is already
    # the strongest and most specific.
    for kw in cache.keywords:
        if kw.weight < reference.KEYWORD_MIN_CONFIDENCE:
            break  # sorted, so everything after is weaker too
        if contains_token(name, kw.keyword):
            return Match(
                item_name=name,
                category=kw.category,
                # Present for the 220 curated keywords (migration 0011), null
                # for the google-taxonomy bulk. Stage 4 is the pipeline's
                # biggest contributor, so it was also the biggest hole in
                # subcategory coverage.
                subcategory=kw.subcategory,
                confidence=kw.weight,
                step=STEP_KEYWORD,
                method="keyword_match",
                matched_on=kw.keyword,
                needs_review=False,
            )
    return None


async def _run_stages(
    raw_name: str,
    shop: shop_context.ShopContext | None = None,
    user_id: str | None = None,
) -> Match:
    """Run the stages in order and return the first confident hit.

    `shop` is the receipt-level context from the shop name, when the merchant
    is one that sells a single category (KFC, a cinema, a transit operator).
    It is consulted ONLY after every item-level stage has failed, so it can
    rescue items no catalog would ever contain without ever overwriting a
    correct item-level match.
    """
    name = normalize(raw_name)

    if not name:
        return Match(raw_name, None, None, 0.0, STEP_REVIEW,
                     "empty_name", None, True)

    # Not a purchase: the engine's tax row. Never categorized — the amount
    # belongs on receipts.tax_amount (migration 0002).
    if is_tax_line(name):
        return Match(raw_name, None, None, 0.0, STEP_REVIEW,
                     "tax_line_excluded", None, False)

    hit = await _stages_1_to_4(name, raw_name, user_id)
    if hit:
        return hit

    hit = _stage_5_classifier(name, raw_name)
    if hit:
        return hit

    return _fallback(raw_name, shop)


async def _stages_1_to_4(name: str, raw_name: str, user_id: str | None) -> Match | None:
    """The lookup stages: catalog exact, catalog fuzzy, brand, keyword.

    Deterministic and cheap, so they run in front of any model — and they
    are where Transport, Bills and Entertainment actually get caught, which
    the catalog cannot teach a model (CATEGORIZATION.md §2).
    """
    for hit in (await _exact(name, user_id), await _fuzzy(name, user_id)):
        if hit:
            hit.item_name = raw_name
            return hit

    for hit in (_brand(name, raw_name), _keyword(name)):
        if hit:
            hit.item_name = raw_name
            return hit
    return None


def _stage_5_classifier(name: str, raw_name: str) -> Match | None:
    """Stage 5 — the ML classifier. Generalises instead of looking up, so a
    name that is in no catalog can still be placed. It declines below
    classifier.MIN_CONFIDENCE, because a wrong category is silent and a
    deferred one merely costs a tap. See classifier.py for the measurements
    behind that threshold.

    Kept as the floor under the Qwen adapter: when CATEGORIZE_WITH_ENGINE is
    on, this answers whatever the model declined, so enabling the model can
    add coverage but never take it away.
    """
    predicted, confidence = classifier.get().predict(name)
    if predicted is not None and confidence >= classifier.MIN_CONFIDENCE:
        return Match(
            item_name=raw_name,
            category=predicted,
            subcategory=None,
            confidence=round(confidence, 3),
            step=STEP_ML,
            method="ml_ngram_nb",
            matched_on=None,
            needs_review=False,
        )
    return None


def _fallback(raw_name: str, shop: shop_context.ShopContext | None) -> Match:
    """Step 0 — receipt-level fallback. Only reached when nothing item-level
    matched, and only populated for unambiguous single-category merchants
    (shop_context.SINGLE_CATEGORY_SUBCATEGORIES). Confidence 0.75: below a
    brand hit, because it reasons from the receipt rather than the item, but
    comfortably above the review threshold. Otherwise: stage 6, user review.
    """
    if shop is not None:
        return Match(
            item_name=raw_name,
            category=shop.category,
            subcategory=shop.subcategory,
            confidence=0.75,
            step=STEP_SHOP,
            method="shop_context",
            matched_on=shop.matched_on,
            needs_review=False,
        )

    return Match(
        item_name=raw_name,
        category=None,
        subcategory=None,
        confidence=0.0,
        step=STEP_REVIEW,
        method="needs_user_review",
        matched_on=None,
        needs_review=True,
    )


async def categorize_items(
    names: list[str], shop_name: str | None = None
) -> list[Match]:
    await reference.ensure_loaded()
    shop = shop_context.resolve(shop_name)
    return [await categorize_one(n, shop) for n in names]


async def categorize_batch(
    items: list[dict],
    shop: shop_context.ShopContext | None = None,
    user_id: str | None = None,
    shop_name: str | None = None,
) -> list[Match]:
    """Categorize one receipt's items, using the engine model for stage 5.

    `items` are {"name": str, "name_en": str | None} in receipt order.

    Stages 1-4 run per item as always. Everything they leave is sent to the
    engine in ONE request, with the shop name and the sibling items as
    context — which is the whole reason this is a batch and not a loop: a 2B
    model places "น้ำแข็ง" correctly only when it can see whether the receipt
    is a hotpot restaurant or a supermarket.

    Anything the model declines, or every item if the engine is off,
    unreachable or slow, falls through to the in-process classifier and then
    to step 0 / review — exactly the path taken when the flag is off. A
    missing GPU can therefore never stop a receipt being saved.
    """
    settings = get_settings()
    if not settings.categorize_with_engine:
        return [await categorize_one(i["name"], shop, user_id) for i in items]

    results: list[Match | None] = []
    pending: list[tuple[int, dict]] = []
    for index, item in enumerate(items):
        raw_name = item["name"]
        name = normalize(raw_name)
        if not name:
            results.append(Match(raw_name, None, None, 0.0, STEP_REVIEW,
                                 "empty_name", None, True))
            continue
        if is_tax_line(name):
            results.append(Match(raw_name, None, None, 0.0, STEP_REVIEW,
                                 "tax_line_excluded", None, False))
            continue
        hit = await _stages_1_to_4(name, raw_name, user_id)
        results.append(hit)
        if hit is None:
            pending.append((index, item))

    for start in range(0, len(pending), settings.categorize_batch_size):
        chunk = pending[start:start + settings.categorize_batch_size]
        labels = await engine_proxy.categorize(shop_name, [i for _, i in chunk])
        if labels is None:
            continue
        for (index, item), label in zip(chunk, labels):
            category = label.get("category") if isinstance(label, dict) else None
            if category not in CATEGORIES:
                # The engine validates too; this is the second lock on the
                # door, because a bad category reaches analytics silently.
                continue
            subcategory = label.get("subcategory") or None
            results[index] = Match(
                item_name=item["name"],
                category=category,
                subcategory=subcategory,
                # Between a keyword match (0.70+) and a fuzzy one (0.80):
                # it generalises rather than looking up, and it has not yet
                # been measured on real receipts. Revisit with the eval.
                confidence=0.85,
                step=STEP_ML,
                method="qwen_categorize",
                matched_on=None,
                needs_review=False,
            )

    out: list[Match] = []
    for item, match in zip(items, results):
        if match is None:
            raw_name = item["name"]
            match = (_stage_5_classifier(normalize(raw_name), raw_name)
                     or _fallback(raw_name, shop))
        if match.category and not match.subcategory:
            inferred = classifier.predict_subcategory(match.category, match.item_name)
            if inferred:
                match.subcategory = inferred
        out.append(match)
    return out


async def categorize_one(
    raw_name: str,
    shop: shop_context.ShopContext | None = None,
    user_id: str | None = None,
) -> Match:
    """Run the pipeline, then fill in a subcategory if nothing supplied one.

    The subcategory model is a FALLBACK, applied after the stages have had
    their say and only when the winning stage left it null. A row in
    `products` or `brands` is a recorded fact and this is an inference, so the
    inference never overwrites the fact.

    It matters most for stages 1-2: 3,934 of the catalogue's 5,190 products —
    every 7-Eleven row — carry no subcategory at all, so an exact match on the
    shop people scan most could name a category and nothing else. Stages 4 and
    5 benefit too.
    """
    match = await _run_stages(raw_name, shop, user_id)
    if match.category and not match.subcategory:
        inferred = classifier.predict_subcategory(match.category, match.item_name)
        if inferred:
            match.subcategory = inferred
    return match
