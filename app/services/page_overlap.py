"""Remove lines duplicated by a multi-page capture's overlap.

WHY THIS EXISTS, GIVEN THE ENGINE ALREADY STITCHES
--------------------------------------------------
A long receipt is shot as several overlapping photos. The engine OCRs each
page separately and removes the overlap by matching repeated LINES before it
calls the model. That works when the two passes read the shared region the
same way — and on a real CP Axtra receipt they did not:

    page 1 ...  หอมแยกปอกเปลือก ากิรลกริม ... 9.8 8.87 6666 00000 66666 ...
    page 2 ...  หอมแบกปอกเปลือก ากิรลกรัม ... 林 塚 及 波 旅 ...

Same physical lines, two very different transcriptions: one page collapsed the
region into a run-on line with digit noise, the other produced different noise
again. No two lines matched, the stitcher reported no seam, and the model was
handed both copies — so the receipt summed ฿47.50 over its printed total.

Line matching cannot fix that. This runs afterwards, on the EXTRACTED items,
where the receipt's own printed total is available as evidence.

THE RULE
--------
Overlap is POSITIONAL, and that constrains the problem far more than a name
match does. The photos are taken top to bottom, so a duplicated line can only
ever be the tail of one page reappearing as the head of the next. It follows
that:

  * duplicates form one CONTIGUOUS run, not a scattering;
  * the run starts at the first line that repeats an earlier one;
  * the run must be at least TWO lines — one repeat on its own is
    indistinguishable from buying the same thing twice;
  * the moment a line does NOT repeat an earlier one, the overlap is over —
    everything below it is new, and no line past that point is a candidate,
    however similar it looks to something above.

Two identical lines far apart are therefore left alone. A shopper really can
buy two of the same thing, and a till really does print it twice; only the
seam between two photographs produces a repeated BLOCK.

The item boundary between pages is not on the wire — the engine merges the
pages before extraction, so the request is one flat list. It does not need to
be: the first repeated line marks where the second page's head begins, which
is the same thing.

OCR VARIANCE INSIDE THE SEAM
----------------------------
The two passes rarely agree character for character, so exact name equality
alone ends the run too early. `แครอทหั่นดอก` and `แครอทหั่นตอก` are one product
read twice, differing by a single character.

Names are therefore compared with a similarity ratio, but ONLY inside a seam
and ONLY when the price matches to the satang. Both constraints matter:

  * Position already establishes these lines sit at a page boundary, which is
    what makes a near-match evidence of a re-read rather than a coincidence.
    The same comparison across a whole receipt would merge "Coke 325ml" and
    "Coke 500ml" wherever they happened to fall.
  * The price is the anchor. An OCR error in a PRICE is a different failure
    and cannot be repaired by name similarity — two lines whose prices differ
    are treated as different lines.

WHAT COUNTS AS PROOF
--------------------
Price first, then name. A price is a number the OCR either read or did not;
a name is a string it can garble in a dozen ways, so comparing prices is the
stronger test and comparing names is the confirmation. Equal price + a
near-identical name, inside a seam, is an overlap. There is nothing else it
could reasonably be.

The printed total is NOT required to agree before acting. It was, briefly, and
that was wrong: the same capture that duplicates lines also mis-reads prices
and drops lines, so the total can disagree for reasons that have nothing to do
with the duplicates. Holding the deletion hostage to the total means a receipt
with one bad price keeps its duplicates too. The gap is reported instead.

ONLY MULTI-PAGE CAPTURES
------------------------
A seam requires a seam. A receipt shot in one photo has no page boundary, so
this does not run at all on one — which is what keeps an ordinary shopping
trip safe: someone who buys two of a thing, and a till that prints two
identical lines next to each other, are never examined in the first place.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from difflib import SequenceMatcher
from typing import Sequence

# How alike two names must read to count as one line seen twice.
#
# A single mis-read character in a 30-character Thai product name scores about
# 0.97; two genuinely different products of the same price usually differ by a
# whole word and score well below 0.85. Chosen with the price already required
# to match exactly, which carries most of the weight.
SIMILARITY_THRESHOLD = 0.85

@dataclass(frozen=True)
class OverlapResult:
    """What the pass decided, so the caller can log or surface it."""

    kept: list           # the items to persist, in their original order
    removed: list        # duplicates dropped
    before: Decimal      # item sum as received
    after: Decimal       # item sum after removals
    suspects: list       # reserved: matches too weak to act on

    @property
    def removed_count(self) -> int:
        return len(self.removed)

    @property
    def suspect_count(self) -> int:
        return len(self.suspects)


def _norm(name: str) -> str:
    """Collapse whitespace and case for comparison only.

    Deliberately mild: this decides whether two lines are the SAME line, and
    anything more aggressive starts merging different products.
    """
    return " ".join((name or "").split()).casefold()


def _same_name(a: tuple[str, Decimal], b: tuple[str, Decimal]) -> bool:
    """Whether two lines name the same product, price ignored.

    Used only INSIDE a seam, where the alternative explanation — two
    different products with near-identical Thai names, a few lines apart, at
    a page boundary — is far less likely than one line read twice with one
    price misread.
    """
    if a[0] == b[0]:
        return True
    return SequenceMatcher(None, a[0], b[0]).ratio() >= SIMILARITY_THRESHOLD


def _same_line(a: tuple[str, Decimal], b: tuple[str, Decimal]) -> bool:
    """Whether two (name, price) pairs are one receipt line read twice.

    Price must be identical; the name may vary as OCR does.
    """
    if a[1] != b[1]:
        return False
    if a[0] == b[0]:
        return True
    return SequenceMatcher(None, a[0], b[0]).ratio() >= SIMILARITY_THRESHOLD


def dedupe_overlapping_items(
    items: Sequence,
    total: Decimal | None,
    *,
    page_count: int = 1,
    price_of=lambda i: i.price,
    name_of=lambda i: i.name,
) -> OverlapResult:
    """Drop the block of lines the page overlap duplicated.

    `items` is any sequence of objects carrying a name and a price; the two
    accessors keep this usable for both the request schema and plain rows.
    `page_count` is how many photos the receipt was captured from.
    """
    kept = list(items)
    before = sum((Decimal(str(price_of(i))) for i in kept), Decimal("0"))

    # No seam without a second page.
    if page_count < 2:
        return OverlapResult(kept, [], before, before, [])

    proven, suspect = _overlap_run(kept, price_of, name_of)
    # A seam is at least two lines. One repeated line carries no positional
    # evidence at all — "photographed twice" and "bought twice" look identical
    # — and acting on it deletes a real purchase.
    if len(proven) + len(suspect) < 2:
        return OverlapResult(kept, [], before, before, [])

    seam_start = min(proven + suspect)
    # Flag both halves of every unproven pair, before anything is removed, so
    # the indices still refer to the list the caller handed in.
    flagged = set()
    for idx in suspect:
        flagged.add(idx)
        partner = _partner_of(kept, idx, seam_start, price_of, name_of)
        if partner is not None:
            flagged.add(partner)

    drop = set(proven)
    removed = [kept[i] for i in sorted(drop)]
    survivors = [item for i, item in enumerate(kept) if i not in drop]
    suspects = [kept[i] for i in sorted(flagged)]
    after = sum((Decimal(str(price_of(i))) for i in survivors), Decimal("0"))
    return OverlapResult(survivors, removed, before, after, suspects)


def _overlap_run(items: list, price_of, name_of) -> tuple[list[int], list[int]]:
    """The contiguous block that repeats earlier lines.

    Returns `(proven, suspect)` indices. A line is PROVEN a duplicate when its
    price matches to the satang and its name is near-identical. It is a
    SUSPECT when the name matches but the price does not — which happens when
    a photo cuts between a product's name and its price line, leaving the
    model to supply a price from somewhere else.

    A suspect does not end the run. It is still part of the seam; it is just
    not safe to delete, because nothing here can say which of the two prices
    is the real one.
    """
    def key(item) -> tuple[str, Decimal]:
        return (_norm(name_of(item)), Decimal(str(price_of(item))))

    seen: list[tuple[str, Decimal]] = []
    start = None
    for idx, item in enumerate(items):
        k = key(item)
        if any(_same_line(k, earlier) for earlier in seen):
            start = idx
            break
        seen.append(k)

    if start is None:
        return [], []

    # Everything above the seam is what a page-2 line may repeat. Frozen here:
    # a duplicate inside the run must match something from the FIRST page, not
    # another line of the run.
    above = [key(items[i]) for i in range(start)]

    proven: list[int] = []
    suspect: list[int] = []
    for idx in range(start, len(items)):
        k = key(items[idx])
        if any(_same_line(k, earlier) for earlier in above):
            proven.append(idx)
        elif any(_same_name(k, earlier) for earlier in above):
            suspect.append(idx)
        else:
            break
    return proven, suspect


def _partner_of(items: list, idx: int, limit: int, price_of, name_of) -> int | None:
    """The earlier line a suspect is a re-read of, so BOTH can be flagged.

    Flagging only the second copy would leave the user comparing a marked line
    against an unmarked one and wondering which to trust.
    """
    def key(item) -> tuple[str, Decimal]:
        return (_norm(name_of(item)), Decimal(str(price_of(item))))

    target = key(items[idx])
    for i in range(limit):
        if _same_name(target, key(items[i])):
            return i
    return None
