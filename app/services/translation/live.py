"""Translate item names on the request path, for names the catalog does not know.

The layering this fills a hole in:

    1. products.name_alt   a retailer's own English, or one a user corrected.
                           Best, and free — it arrives with the stage-1 match.
    2. HERE: Azure         for a Thai name no catalog row matched.
    3. the phone's ML Kit  offline, no key, and visibly weaker: it rendered
                           "หอมใหญ่ปอกเปลือก" (peeled onion) as "Michaen,
                           peeled" and "ข้าวหอมมะลิแกะเม็ด" (shelled jasmine
                           rice) as "Jasmine rice, sheep" — แกะ is both
                           "shell" and "sheep" and it picked the animal.
    4. null                the UI shows the Thai.

Azure sits above ML Kit because it is measurably better on exactly these
strings (the catalog backfill produced "Fa Thai Pork Seasoning Powder 165 g"
and similar for 4,132 of them), and below the catalog because a retailer's
own name beats any machine's.

It is paid for ONCE per distinct name: whatever this returns is stored on
expense_items.name_en, and the learning loop copies that into
products.name_alt when the user confirms — so the next receipt with that item
is a stage-1 hit and never reaches here. A receipt is ~82 characters of
translatable text, so the 2M/month free tier covers ~24,000 receipts.

Every failure is silent and returns nothing: no key, no network, a 429, a
slow answer. The caller falls back to whatever the phone produced, which is
the behaviour before this existed. A translation is never worth failing a
receipt over.
"""

from __future__ import annotations

import asyncio
import logging

from app.core.config import get_settings
from app.services.translation import needs_translation
from app.services.translation.azure import AzureTranslator, TranslationError

logger = logging.getLogger(__name__)

# Two attempts, not the backfill's eight. On the request path a retry is a
# user waiting; the fallback costs them nothing and the name is translated
# properly the next time the item is seen.
_MAX_RETRIES = 2
# Whole-receipt budget. Beyond it, the rest keep the phone's translation.
_TIMEOUT_S = 6.0

_translator: AzureTranslator | None = None
_translator_failed = False

# Distinct names seen since startup. Small (a few thousand at most), and it
# stops a re-scan of the same receipt paying twice before the learning loop
# has had a chance to cache anything.
_memo: dict[str, str] = {}


def _get_translator() -> AzureTranslator | None:
    global _translator, _translator_failed
    if _translator is not None or _translator_failed:
        return _translator
    settings = get_settings()
    if not settings.azure_translator_key:
        _translator_failed = True
        return None
    try:
        _translator = AzureTranslator(
            key=settings.azure_translator_key,
            region=settings.azure_translator_region,
            max_retries=_MAX_RETRIES,
            # No pacing on the request path: the sleep it uses to stay under
            # the per-minute cap would block a user. Receipts are tiny and
            # the backfill is what actually approaches that limit.
            chars_per_minute=0,
        )
    except TranslationError as exc:
        logger.warning("azure translator unavailable: %s", exc)
        _translator_failed = True
    return _translator


def reset() -> None:
    """Tests share a process."""
    global _translator, _translator_failed
    _translator = None
    _translator_failed = False
    _memo.clear()


def _tidy(text: str) -> str:
    """Trailing separators the translator sometimes leaves on a fragment —
    "500 g peeled onion;" — which read as a typo on the review screen. A
    trailing period is left alone: "500 ml." is how the unit is written."""
    return text.strip().rstrip(";,").strip()


async def translate_names(names: list[str]) -> dict[str, str]:
    """{thai name: english}, for whichever names this could translate.

    Returns {} rather than raising, always. Names with no Thai in them are
    skipped — they are already readable, and sending them would cost quota
    to have a translator "improve" an English product name.
    """
    wanted = {n.strip() for n in names if needs_translation(n)}
    if not wanted:
        return {}

    out = {n: _memo[n] for n in wanted if n in _memo}
    pending = sorted(wanted - out.keys())
    if not pending:
        return out

    translator = _get_translator()
    if translator is None:
        return out

    try:
        # Sync httpx by design (the backfill wants back-pressure), so it goes
        # off the event loop rather than stalling every other request.
        translated = await asyncio.wait_for(
            asyncio.to_thread(translator.translate, pending), timeout=_TIMEOUT_S
        )
    except (TranslationError, TimeoutError, asyncio.TimeoutError) as exc:
        logger.info("live translation declined for %d name(s): %s", len(pending), exc)
        return out
    except Exception:  # noqa: BLE001 — a translation must never fail a receipt
        logger.warning("live translation failed", exc_info=True)
        return out

    for name, english in zip(pending, translated):
        english = _tidy(english)
        # An answer identical to the input means it could not translate it;
        # storing that would block a better one later.
        if english and english != name:
            _memo[name] = english
            out[name] = english
    return out
