"""Text matching primitives for pipeline stages 3-4.

Why this is Python and not SQL
-----------------------------
Stages 3 and 4 ask "does this brand/keyword appear inside the item name?",
and the answer depends on the script:

  * Thai has no spaces between words, so a token match is a plain substring
    check.
  * Latin needs word boundaries, or "ais" (the telco) matches inside
    "raisin" and files a bag of raisins under Bills & Utilities.

Python's own `\\b` does NOT work here: Thai combining marks (์, ิ) are not
word characters, so `\\bมาม่า\\b` fails to match inside real Thai text.
test/SESSION_PROGRESS.md records this as the bug where NO Thai brand or
keyword matched at all until it was fixed with an explicit implementation.

Expressing that per-script rule in SQL would mean a regex evaluated per row
per item. The reference data is small (158 brands / 419 tokens / 2,265
keywords), so it is loaded into memory once and matched here — the same
shape as the working prototype, just sourced from Postgres.

Ported from test/backend/categorizer.py::_contains_token, behaviour intact.
"""

from __future__ import annotations

import re

THAI_RANGE_START = "฀"
THAI_RANGE_END = "๿"


def normalize(text: str) -> str:
    """Lowercase and collapse whitespace. Every stored token and every item
    name goes through this, so both sides of a comparison agree."""
    return re.sub(r"\s+", " ", text.strip().lower())


def is_thai(text: str) -> bool:
    return any(THAI_RANGE_START <= ch <= THAI_RANGE_END for ch in text)


def contains_token(haystack: str, needle: str) -> bool:
    """True if `needle` occurs in `haystack` as a match for its script.

    Both arguments are expected to be normalize()d already.

    Thai needle  -> plain substring (no word boundaries exist to check).
    Latin needle -> must not be flanked by alphanumerics, so "ais" hits
                    "AIS 300" but not "raisin".
    """
    if not needle or not haystack:
        return False

    if is_thai(needle):
        return needle in haystack

    start = 0
    n = len(needle)
    while True:
        idx = haystack.find(needle, start)
        if idx == -1:
            return False
        before = haystack[idx - 1] if idx > 0 else ""
        after = haystack[idx + n] if idx + n < len(haystack) else ""
        if not before.isalnum() and not after.isalnum():
            return True
        start = idx + 1


MIN_PREFIX_TOKEN = 4
"""Shortest brand token allowed to match as a prefix. `mk`, `dq` and `a&w`
stay boundary-only: two characters welded to a longer word are noise."""


def contains_brand_token(haystack: str, needle: str, raw: str = "") -> bool:
    """Like [contains_token], but also matches a brand welded to the next word.

    A till does not print spaces the way a catalogue does. Watsons prints
    `NiveaBodysePdrn3` and `ColgateTP Optic Health`, so the boundary rule in
    [contains_token] rejects `nivea` and `colgate` — the brand is there, and
    stage 3 could not see it. All four items on a real Watsons receipt reached
    the user uncategorized for this reason.

    Relaxing the rule for BRANDS specifically is safe in a way it would not be
    for keywords: a brand is a distinctive made-up string, where a keyword is
    an ordinary word. `egg` and `milk` turn up inside other words constantly;
    `nivea` and `colgate` do not.

    But "not constantly" is not "never". Measured across all 5,190 catalogue
    names, a bare prefix rule produced 8 new matches of which 2 were wrong,
    both the same shape: `major` (Major Cineplex) inside `majorette`, a
    toy-car brand. A length floor cannot separate those cases — `majorette`
    is longer than `nivea`.

    What separates them is CASE. `NiveaBodyse` and `ColgateTP` change case
    exactly where the word ends, because that is how a POS name is built out
    of parts; `majorette` is one ordinary word and does not. So a prefix match
    additionally requires a lower-to-upper transition (or a letter-to-digit
    one) immediately after the token, read from the RAW name before
    lowercasing.

    `raw` is the item name as the engine emitted it. Without it this degrades
    to [contains_token], which is the old, stricter behaviour.
    """
    if contains_token(haystack, needle):
        return True
    if not raw or not needle or is_thai(needle) or len(needle) < MIN_PREFIX_TOKEN:
        return False

    lowered = raw.lower()
    n = len(needle)
    start = 0
    while True:
        idx = lowered.find(needle, start)
        if idx == -1:
            return False
        start = idx + 1
        # Must still begin at a word start — a brand is a prefix of the part
        # it belongs to, never buried inside it.
        if idx > 0 and raw[idx - 1].isalnum():
            continue
        if idx + n >= len(raw):
            continue
        prev, nxt = raw[idx + n - 1], raw[idx + n]
        if prev.islower() and nxt.isupper():
            return True          # NiveaBodyse, ColgateTP
        if prev.isalpha() and nxt.isdigit():
            return True          # Nivea50


# Lines the extraction engine emits that are not products and must never be
# categorized. The engine adds a "vat"/"tax" row when tax sits on top of the
# listed prices (engine/task.md rule 3); that amount belongs in
# receipts.tax_amount, not in expense_items under some spending category.
TAX_LINE_TOKENS = ("vat", "tax", "ภาษี")


def is_tax_line(item_name: str) -> bool:
    """True if this line is the engine's tax row rather than a purchase."""
    low = normalize(item_name)
    if is_thai(low):
        return any(tok in low for tok in TAX_LINE_TOKENS if is_thai(tok))
    return any(contains_token(low, tok) for tok in TAX_LINE_TOKENS if not is_thai(tok))
