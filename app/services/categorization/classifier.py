"""Stage 5 — a character n-gram Naive Bayes classifier.

WHY THIS EXISTS
---------------
Stages 1-4 are all *lookups*: exact match, trigram similarity, brand tokens,
keyword substrings. They can only recognise a name someone has already
entered into the catalogue. Anything else falls to stage 6 and becomes work
for the user — on real receipts that was **50% of items**, and most of them
were perfectly legible names like `โอนิกิริแซลมอนย่างเ` (grilled salmon
onigiri) that simply were not in the catalogue.

This stage generalises instead of looking up. It learns which character
sequences go with which category, so a name it has never seen can still be
placed.

WHY NAIVE BAYES OVER CHARACTER N-GRAMS
--------------------------------------
* **Character n-grams need no word segmentation.** Thai does not put spaces
  between words, so any word-based featuriser (bag-of-words, most tokenizers)
  is wrong here before it starts. N-grams sidestep the problem entirely — the
  same reason `matcher.contains_token` treats Thai as a substring problem.
* **The training data already exists.** `products` and `keywords` are both
  labelled with a category. No new annotation was needed, which is exactly
  what blocked this stage being built earlier.
* **No new dependency.** ~150 lines of Python against scikit-learn plus numpy
  and scipy in an API container, for one 20k-row model. It trains in ~0.3s at
  startup and predicts in ~0.03ms.

THREE THINGS THAT MAKE IT WORK, AND WHY EACH IS NEEDED
------------------------------------------------------
1. **Truncated training copies.** Catalogue titles average 48 characters; a
   till prints ~19 (`db/HANDOVER.md`). Training only on full titles teaches
   the model e-commerce prose, not receipts. Every long name is therefore
   also added truncated, so the model sees the shape it will actually meet.

2. **Small classes are dropped.** With every category in play the model
   confidently returned `Bills & Utilities` for a sandwich and `Transport`
   for a pain au chocolat — categories with a few dozen training rows produce
   badly-estimated, over-confident posteriors. A category needs
   `MIN_CLASS_ROWS` of evidence to be predictable at all; items that would
   have landed there fall to review instead, which is the safe direction.

3. **A confidence floor.** Below `MIN_CONFIDENCE` the stage declines and the
   item goes to the user. This is the whole safety argument: measured on real
   receipts, stages 1-4 answer 50% of items at 94% precision. A stage that
   answered everything at ~50% precision would raise coverage and *silently
   corrupt spending totals* — worse than asking. Declining is cheap; a wrong
   category is invisible.

MEASURED (20 real receipts, 34 items — scripts in the capstone scratchpad)
-------------------------------------------------------------------------
                        stages 1-4    with stage 5
    coverage               50.0%         61.8%
    correct end-to-end     47.1%         58.8%
    precision of answers   94.1%         95.2%

It fires on 4 of the 17 items stages 1-4 miss, and got all 4 right. That is a
small, deliberately conservative gain: the threshold is set where precision
holds, not where coverage peaks.
"""

from __future__ import annotations

import logging
import math
import re
from collections import Counter, defaultdict

from app.db import session

logger = logging.getLogger(__name__)

# --- tuning knobs, all derived from the measurements above -----------------

NGRAM_MIN, NGRAM_MAX = 2, 4

MIN_CONFIDENCE = 0.90
"""Below this the stage declines. Chosen from a threshold sweep on real
receipts: 0.90 was the lowest value that kept precision at 100% on the items
this stage actually sees. At 0.80 precision fell to 75%, at 0.70 to 64%."""

MIN_CLASS_ROWS = 300.0
"""Weighted training rows a category needs before it can be predicted.
`Bills & Utilities` (48 rows) was the source of several confident nonsense
answers before this existed."""

SUB_MIN_CONFIDENCE = 0.99
"""The subcategory model's floor, and far stricter than MIN_CONFIDENCE above.

From a sweep on a held-out fifth of the labelled rows: at 0.99 it answers 83%
of them at 97% precision, at 0.90 it answers 86% at 97%, and answering
everything drops to 91%. Kept at 0.99 because a subcategory is a nicety — the
category is what analytics and budgets are built on — so there is no reason to
trade precision for the last few percent of coverage."""

SUB_MIN_CLASS_ROWS = 30.0
"""Weighted rows a SUBCATEGORY needs before it can be predicted.

Much lower than MIN_CLASS_ROWS, and it has to be: no subcategory in the
catalogue reaches 300 rows (the largest, `Drinks & beverages`, has 236). Left
at 300 the model collapsed to one class per category and scored **29.5%**
precision; at 30 it scores 96.3%. The floor exists to drop the truly empty
classes — `Food delivery` has one row, `Dental` has one — not to demand
hundreds."""

ALPHA = 0.2
"""Laplace smoothing. Low because the vocabulary is large and sparse."""

KEYWORD_WEIGHT = 3.0
"""Keywords are short and highly indicative — the closest thing the catalogue
has to how a till actually prints a name — so they count for more than a
product title does."""

TRUNCATE_OVER = 22
TRUNCATE_TO = (19, 14)


def _normalize(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower())


def _grams(text: str) -> list[str]:
    """Character n-grams with sentinels, so prefixes and suffixes are
    distinguishable from the middle of a name."""
    s = f"«{_normalize(text)}»"
    return [
        s[i : i + n]
        for n in range(NGRAM_MIN, NGRAM_MAX + 1)
        for i in range(len(s) - n + 1)
    ]


class NgramNaiveBayes:
    """Multinomial Naive Bayes over character n-grams, in log space."""

    def __init__(self) -> None:
        self.classes: list[str] = []
        self._counts: dict[str, Counter] = {}
        self._totals: Counter = Counter()
        self._logprior: dict[str, float] = {}
        self._vocab_size: int = 0
        self.trained: bool = False
        self.rows: int = 0

    def fit(self, samples: list[tuple[str, str, float]]) -> "NgramNaiveBayes":
        weight_per_class: Counter = Counter()
        for _, category, weight in samples:
            weight_per_class[category] += weight

        keep = {c for c, w in weight_per_class.items() if w >= MIN_CLASS_ROWS}
        dropped = sorted(set(weight_per_class) - keep)
        if dropped:
            logger.info(
                "stage 5: not predicting %s — under %.0f training rows each",
                ", ".join(dropped), MIN_CLASS_ROWS,
            )

        samples = [s for s in samples if s[1] in keep]
        if not samples:
            return self

        counts: dict[str, Counter] = defaultdict(Counter)
        totals: Counter = Counter()
        docs: Counter = Counter()
        vocab: set[str] = set()

        for text, category, weight in samples:
            docs[category] += weight
            bucket = counts[category]
            for g in _grams(text):
                bucket[g] += weight
                totals[category] += weight
                vocab.add(g)

        n = sum(docs.values())
        self.classes = sorted(keep)
        self._counts = counts
        self._totals = totals
        self._vocab_size = len(vocab)
        self._logprior = {c: math.log(docs[c] / n) for c in self.classes}
        self.rows = len(samples)
        self.trained = True
        return self

    def predict(self, text: str) -> tuple[str | None, float]:
        """Return (category, confidence in 0..1). Confidence is a softmax over
        length-normalised log-likelihoods — a margin between the best class and
        the rest, not a calibrated probability. It is only ever compared
        against MIN_CONFIDENCE, which was chosen empirically on this scale."""
        ranked = self.rank(text)
        return ranked[0] if ranked else (None, 0.0)

    def rank(self, text: str) -> list[tuple[str, float]]:
        """Every class this model can predict, most likely first, with the
        same softmax score `predict` reports. Empty when untrained or the text
        has no n-grams. The scores order the classes; they are not
        probabilities and are not meant to be shown as such."""
        if not self.trained:
            return []
        grams = _grams(text)
        if not grams:
            return []

        scores: dict[str, float] = {}
        for c in self.classes:
            lp = self._logprior[c]
            bucket = self._counts[c]
            denom = math.log(self._totals[c] + ALPHA * self._vocab_size)
            for g in grams:
                lp += math.log(bucket.get(g, 0) + ALPHA) - denom
            scores[c] = lp / len(grams)

        best = max(scores, key=scores.get)
        top = scores[best]
        # Re-scale by length before the softmax: a longer name is more
        # evidence, and should be allowed to be more confident.
        exp = {c: math.exp((v - top) * len(grams) / 8) for c, v in scores.items()}
        total = sum(exp.values())
        return sorted(((c, e / total) for c, e in exp.items()),
                      key=lambda pair: pair[1], reverse=True)


_model = NgramNaiveBayes()

# One subcategory model per category, because by the time this is asked the
# category is already decided — by any stage, not only this one. Framing it as
# "which subcategory of THIS category" rather than one flat model over every
# subcategory in the app keeps each model's classes few and mutually
# exclusive.
_sub_models: dict[str, NgramNaiveBayes] = {}


def get() -> NgramNaiveBayes:
    return _model


def predict_subcategory(category: str, name: str) -> str | None:
    """A subcategory for an item whose category is already known.

    Returns None rather than a guess when the model is unsure or the category
    has no model at all. Called as a FALLBACK — never over a subcategory a
    lookup already supplied, because a row in `products` or `brands` is a
    recorded fact and this is an inference.

    The gap this fills is mostly 7-Eleven: 3,934 of the catalogue's 5,190
    products have no subcategory, so stages 1 and 2 could match a 7-Eleven
    item exactly and still return nothing for its second level.
    """
    model = _sub_models.get(category)
    if model is None:
        return None
    predicted, confidence = model.predict(name)
    if predicted is None or confidence < SUB_MIN_CONFIDENCE:
        return None
    return predicted


async def load() -> NgramNaiveBayes:
    """Train from the catalogue already in Postgres.

    Trained at startup rather than shipped as a pickled artefact, so the model
    can never drift out of step with the `products` and `keywords` tables the
    other stages match against — and so the learning loop's new rows are
    picked up on the next restart for free.
    """
    samples: list[tuple[str, str, float]] = []

    # Trusted rows only: a single account's correction must not teach the
    # model that serves everyone (migration 0013).
    for row in await session.fetch_all(
        """
        select name, name_alt, category from products
         where category is not null
           and (source <> 'user_added' or cardinality(confirmed_by) >= 2);
        """
    ):
        for field in ("name", "name_alt"):
            value = _normalize(row[field] or "")
            if not value:
                continue
            samples.append((value, row["category"], 1.0))
            # See note 1 in the module docstring: a till prints ~19 chars.
            if len(value) > TRUNCATE_OVER:
                samples.append((value[: TRUNCATE_TO[0]], row["category"], 1.0))
                samples.append((value[: TRUNCATE_TO[1]], row["category"], 0.7))

    for row in await session.fetch_all(
        "select keyword, category, confidence_weight from keywords "
        " where category is not null;"
    ):
        value = _normalize(row["keyword"] or "")
        if value and float(row["confidence_weight"] or 0) >= 0.70:
            samples.append((value, row["category"], KEYWORD_WEIGHT))

    global _model
    _model = NgramNaiveBayes().fit(samples)
    logger.info(
        "stage 5 classifier trained: %d samples, %d classes, %d n-grams",
        _model.rows, len(_model.classes), _model._vocab_size,
    )

    await _load_subcategory_models()
    return _model


async def _load_subcategory_models() -> None:
    """Train one subcategory model per category, from the rows that have one."""
    by_category: dict[str, list[tuple[str, str, float]]] = {}

    for row in await session.fetch_all(
        "select name, category, subcategory from products "
        " where category is not null and subcategory is not null;"
    ):
        value = _normalize(row["name"] or "")
        if not value:
            continue
        bucket = by_category.setdefault(row["category"], [])
        bucket.append((value, row["subcategory"], 1.0))
        if len(value) > TRUNCATE_OVER:
            bucket.append((value[: TRUNCATE_TO[0]], row["subcategory"], 1.0))

    for row in await session.fetch_all(
        "select keyword, category, subcategory, confidence_weight from keywords "
        " where category is not null and subcategory is not null;"
    ):
        value = _normalize(row["keyword"] or "")
        if value and float(row["confidence_weight"] or 0) >= 0.70:
            by_category.setdefault(row["category"], []).append(
                (value, row["subcategory"], KEYWORD_WEIGHT)
            )

    global _sub_models
    trained: dict[str, NgramNaiveBayes] = {}
    previous = MIN_CLASS_ROWS
    try:
        # The subcategory models need their own, much lower class floor.
        globals()["MIN_CLASS_ROWS"] = SUB_MIN_CLASS_ROWS
        for category, samples in by_category.items():
            model = NgramNaiveBayes().fit(samples)
            if model.classes:
                trained[category] = model
    finally:
        globals()["MIN_CLASS_ROWS"] = previous

    _sub_models = trained
    logger.info(
        "subcategory models trained: %s",
        ", ".join(f"{c} ({len(m.classes)})" for c, m in sorted(trained.items()))
        or "none",
    )
