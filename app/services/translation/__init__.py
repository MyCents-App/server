"""Thai -> English translation, used by the one-off catalog backfill only.

Nothing on the request path imports this. At runtime an item's English name
comes from products.name_alt (a catalog hit) or from the phone (ML Kit,
offline); see db/migrations/0012_translations.sql for the layering.
"""

from app.services.translation.text import THAI_RE, needs_translation

__all__ = ["THAI_RE", "needs_translation"]
