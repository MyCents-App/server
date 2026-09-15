"""Which strings are worth sending to a translator.

A catalog name like "ARO Chicken Egg no.3-4 with Cover 30 pcs" is already
English; paying quota to translate it would at best return it unchanged and
at worst "improve" it. Only text containing Thai script goes out. The same
rule runs on the phone (TranslationService in the app) so both sides agree
on what "needs translating" means.
"""

from __future__ import annotations

import re

# U+0E00-U+0E7F is the Thai block. One character is enough: a mostly-Latin
# name with a Thai unit ("นม UHT 250 มล.") still needs the Thai part read.
THAI_RE = re.compile(r"[฀-๿]")


def needs_translation(text: str | None) -> bool:
    return bool(text) and THAI_RE.search(text) is not None
