"""The backup engine: a hosted vision model reads the receipt photo itself.

The GPU box (engine/) is a workstation that is regularly off, and scanning is
the one feature that dies with it. This serves the same request from a hosted
vision model through OpenRouter — DeepSeek V4.1 Flash by default — and answers
in the engine's own contract (engine/RECEIPT_API.md), key for key and status
for status, so the app, the review screens and the categorization pipeline
cannot tell which one read the receipt. `engine.provider` says, for anyone
who looks.

One call does what the engine splits across Surya and Qwen: the photos go in
(several photos of one long receipt go in together, so there is no line
stitching to get wrong), and one JSON object comes back with:

  - `is_receipt`, judged from the image. The engine's gate can only count
    printed prices in OCR text; a model looking at the photo can tell a menu
    WITH prices from a till receipt, which that rule cannot.
  - the shop, date, items, tax, discount and total, under the engine's rules
    (engine/train/prompts.py): names as printed, line totals, tax and basket
    discounts kept out of the item prices.
  - a category AND a subcategory per item. The engine withholds subcategories
    because its 2B model gets them right ~3 times in 4; a model this size is
    expected to do better, and every one is still validated against the
    taxonomy below — a subcategory that is not one of its category's is
    nulled, never repaired.

What the model is not trusted with is the same list the engine keeps in code
(engine/train/task.md §4-5): money formatting, Buddhist-era years, lifting a
VAT row out of items[], spreading a basket discount, and the reconcile check.

A BACKUP, deliberately. Sending a receipt photo to a third party is exactly
what the self-hosted engine exists to avoid, and the thesis says so. Requests
ask OpenRouter for providers that do not collect data, and nothing here is
the production path unless BACKUP_ENGINE=always.
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import logging
import re
import time
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

import httpx
from PIL import Image, ImageOps

from app.core.config import get_settings
from app.services.categorization.taxonomy import TAXONOMY
from app.services.engine_proxy import EngineReply

logger = logging.getLogger(__name__)

OPENROUTER_BASE = "https://openrouter.ai/api/v1"
# Gemini's OpenAI-compatible surface: same request shape, so the prompt, the
# schema and every check below are shared with the OpenRouter path.
GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta/openai"

# What hosted vision APIs accept as sent.
SUPPORTED_IMAGE_TYPES = frozenset({"image/jpeg", "image/png", "image/webp"})
# What is re-encoded to JPEG here first. An iPhone shoots HEIC, and refusing
# it made the hosted path worse than the GPU engine, which reads it (Surya).
# Pillow reads AVIF itself; HEIC needs pillow-heif's opener.
CONVERTIBLE_IMAGE_TYPES = frozenset({"image/heic", "image/heif", "image/avif"})

try:
    from pillow_heif import register_heif_opener

    register_heif_opener()
except ImportError:  # pragma: no cover — then HEIC is refused, as before
    CONVERTIBLE_IMAGE_TYPES = frozenset({"image/avif"})

MAX_OUTPUT_TOKENS = 4096

RECONCILE_TOLERANCE = Decimal("0.03")  # the engine's 3%
BUDDHIST_OFFSET = 543
_CENT = Decimal("0.01")

# Shown by the app's retake prompt (detail.message). The model's own reason
# travels beside it as detail.modelReason, for the log rather than the user.
NOT_A_RECEIPT_MESSAGE = (
    "This does not look like a receipt. Take a photo of the printed receipt "
    "itself — a menu, a price list or a product is not one."
)

_TAXONOMY_TEXT = "\n".join(f"- {c}: {', '.join(subs)}" for c, subs in TAXONOMY.items())

SYSTEM_PROMPT = f"""You read photos of a Thai/English point-of-sale receipt and return one JSON object.

When there are several photos, they are consecutive, overlapping sections of ONE receipt, in order, top of the receipt first. A line that appears in two photos is the same line: list it once. If you are given text instead of photos, it is the receipt's OCR text — apply the same rules.

First decide "is_receipt". It is true only for a record of a completed purchase or payment that prints amounts: a till receipt, a tax invoice, a restaurant bill, a delivery or e-commerce order receipt, a payment slip. It is false for anything else — a menu (even one with prices), a price list or shelf label, a product, an advertisement, a document, an unrelated screenshot, or a photo too blurred to read. When it is false, give a short "not_receipt_reason", an empty "items" list, and null for every other field.

Categories and their subcategories:
{_TAXONOMY_TEXT}

Rules:
1. "shop_name" and each item "name" are written as the receipt prints them, in the language it prints them (usually Thai). Fix obvious misreadings, but never translate.
2. Prices are line totals, not unit prices. "2 x 39.00 78.00" is ONE item at 78.00.
3. Buy-one-get-one: list the item once. Do not add the free duplicate.
4. A discount line naming a specific item (e.g. "ลด MASITA ROASTE -40.00", "ส่วนลด", "Discount") is NOT an item. Put its amount, without the minus sign, in that item's "discount" and leave the item's "price" exactly as printed. When the same item is printed on several lines and each has its own discount line, give each its own. Otherwise "discount" is null.
5. "tax_amount" is VAT ADDED ON TOP of the item prices. When VAT is already included in the prices (most Thai receipts, e.g. "ราคารวมภาษีมูลค่าเพิ่มแล้ว"), "tax_amount" is null. Never list VAT as an item.
6. "basket_discount" is a discount not tied to any specific item. Do not subtract it from any item price. Otherwise null.
7. "total_price" is the final total the customer paid, as printed.
8. "receipt_date" is the purchase date as YYYY-MM-DD in the Gregorian calendar. Thai receipts often print the Buddhist Era year (2569 = 2026): convert it. null if no date is printed — never guess one.
9. Money values are strings formatted NN.DD: two decimals, no currency symbol, no thousands separator.
10. Every item gets "c" and "s". "c" is one of the eight category names above, spelled exactly, or null. "s" is one of that same category's subcategories, spelled exactly, or null.
11. Use the shop and the other items as context: ice at a restaurant is Food & Dining, ice at a convenience store is Groceries.
12. Prefer null to a guess. A wrong subcategory is worse than none. If you cannot tell what an item is, "c" is null too — never infer a category from the price.
13. Exactly one entry per priced item line, in the order printed. Never merge, drop, reorder or invent items."""

_NULLABLE_STRING = {"type": ["string", "null"]}

RESPONSE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "is_receipt", "not_receipt_reason", "shop_name", "receipt_date",
        "items", "tax_amount", "basket_discount", "total_price",
    ],
    "properties": {
        "is_receipt": {"type": "boolean"},
        "not_receipt_reason": _NULLABLE_STRING,
        "shop_name": _NULLABLE_STRING,
        "receipt_date": _NULLABLE_STRING,
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["name", "price", "discount", "c", "s"],
                "properties": {
                    "name": {"type": "string"},
                    "price": {"type": "string"},
                    "discount": _NULLABLE_STRING,
                    "c": _NULLABLE_STRING,
                    "s": _NULLABLE_STRING,
                },
            },
        },
        "tax_amount": _NULLABLE_STRING,
        "basket_discount": _NULLABLE_STRING,
        "total_price": _NULLABLE_STRING,
    },
}


# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------

def mode() -> str:
    """`fallback`, `always` or `off` — and `off` whenever there is no key."""
    settings = get_settings()
    if not settings.openrouter_api_key.strip():
        return "off"
    value = settings.backup_engine.strip().lower()
    return value if value in {"fallback", "always"} else "off"


def configured() -> bool:
    return mode() != "off"


@dataclass(frozen=True)
class Route:
    """Which hosted model reads the photo, and with whose key.

    Two exist: OpenRouter on the project's key (the D-Day backup), and Gemini
    on a key the USER pasted into the app. Only the transport differs — the
    prompt, the schema and the code layer below are the same for both, so a
    receipt comes out of either in the engine's contract.
    """
    provider: str
    base_url: str
    key: str
    model: str
    # What the error messages call it: the user's own key failing is a
    # different sentence from the project's backup failing.
    label: str
    # Provider-specific request fields, merged into the chat body.
    extra: dict = field(default_factory=dict)
    max_tokens: int = MAX_OUTPUT_TOKENS
    # Tried in order when the model above is busy or over quota.
    fallback_models: tuple[str, ...] = ()


def openrouter() -> Route:
    settings = get_settings()
    return Route(
        provider="openrouter",
        base_url=OPENROUTER_BASE,
        key=settings.openrouter_api_key.strip(),
        model=settings.backup_engine_model,
        label="The backup scanner",
        extra={
            # No thinking. On a Big C receipt with three item discounts it
            # spent all 4,096 tokens reasoning and wrote an answer of 0
            # characters. Reading a receipt into JSON is transcription; the
            # arithmetic that has to be exact (discount spread, reconcile) is
            # done in code below anyway.
            "reasoning": {"enabled": False},
            # Only providers that neither store nor train on the photo, and
            # only ones that honour the schema rather than ignoring it.
            "provider": {"data_collection": "deny", "require_parameters": True},
            "usage": {"include": True},
        },
    )


def gemini(key: str) -> Route:
    """The user's own Gemini key. Held for this request only — never stored
    or logged server-side; the phone sends it with every scan."""
    models = [m.strip() for m in get_settings().gemini_model.split(",") if m.strip()]
    return Route(
        provider="gemini",
        base_url=GEMINI_BASE,
        key=key.strip(),
        model=models[0],
        fallback_models=tuple(models[1:]),
        label="Your Gemini key",
        # Thinking cannot be switched off on Gemini 3 models, and "minimal"
        # is not the floor everywhere: gemini-3.8-flash answered 400 "Thinking
        # level MINIMAL is not supported for this model" on the first real
        # scan (23 Oct). "low" is accepted across the documented models. It
        # still spends tokens, hence the bigger cap — the free tier is not
        # billed per token, so the cap only bounds latency.
        extra={"reasoning_effort": "low"},
        max_tokens=2 * MAX_OUTPUT_TOKENS,
    )


def _client(route: Route | None = None) -> httpx.AsyncClient:
    route = route or openrouter()
    headers = {"Authorization": f"Bearer {route.key}"}
    if route.provider == "openrouter":
        # OpenRouter's attribution header; harmless, and it makes the usage
        # page say which app spent the credits.
        headers["X-Title"] = "MyCents backup engine"
    return httpx.AsyncClient(
        base_url=route.base_url,
        headers=headers,
        timeout=httpx.Timeout(get_settings().backup_engine_timeout_s, connect=15.0),
    )


async def ready() -> dict:
    """Is the key accepted? Asks OpenRouter's key endpoint, which costs nothing.

    Never raises: like engine_proxy.ready, "no" is an answer the capture
    screen shows, not an error.
    """
    settings = get_settings()
    base = {"provider": "openrouter", "model": settings.backup_engine_model,
            "backup": True}
    if not configured():
        return {**base, "ok": False, "reason": "backup engine not configured"}
    try:
        async with _client() as client:
            response = await client.get("/key", timeout=10.0)
    except httpx.HTTPError as exc:
        logger.info("backup engine /key unreachable: %s", exc)
        return {**base, "ok": False, "reason": "backup engine unreachable"}
    if response.status_code != 200:
        return {**base, "ok": False,
                "reason": f"backup engine refused the key ({response.status_code})"}
    try:
        remaining = response.json().get("data", {}).get("limit_remaining")
    except ValueError:
        remaining = None
    return {**base, "ok": True, "limit_remaining": remaining}


async def gemini_ready(key: str) -> dict:
    """Is this Gemini key accepted? Lists models, which spends no quota."""
    route = gemini(key)
    base = {"provider": "gemini", "model": route.model, "own": True}
    try:
        async with _client(route) as client:
            response = await client.get("/models", timeout=10.0)
    except httpx.HTTPError as exc:
        logger.info("gemini /models unreachable: %s", exc)
        return {**base, "ok": False, "reason": "Gemini could not be reached"}
    if response.status_code != 200:
        return {**base, "ok": False,
                "reason": f"Gemini refused the key ({response.status_code})"}
    return {**base, "ok": True}


# --------------------------------------------------------------------------
# Requests
# --------------------------------------------------------------------------

async def extract(files: list[tuple[str, bytes, str]],
                  route: Route | None = None) -> EngineReply:
    """Photos (filename, bytes, sniffed content-type), in capture order."""
    route = route or openrouter()
    readable = SUPPORTED_IMAGE_TYPES | CONVERTIBLE_IMAGE_TYPES
    unsupported = sorted({ctype for _, _, ctype in files} - readable)
    if unsupported:
        return _error(415, f"{route.label} reads JPEG, PNG, WEBP and HEIC photos, "
                           f"not {', '.join(unsupported)}.")
    # Pillow work goes to a thread: decoding and re-encoding a 12 MP photo is
    # ~0.1s of CPU on a laptop and seconds on a 0.1-CPU host, and on the event
    # loop it would stall every other user's request for that long.
    converted = []
    for name, data, ctype in files:
        if ctype in CONVERTIBLE_IMAGE_TYPES:
            jpeg = await asyncio.to_thread(to_jpeg, data)
            if jpeg is None:
                return _error(415, f"{route.label} could not open that "
                                   f"{ctype.split('/')[1].upper()} photo.")
            data, ctype = jpeg, "image/jpeg"
        converted.append((name, data, ctype))
    files = converted
    pages = len(files)
    content: list[dict] = [{
        "type": "text",
        "text": (f"{pages} photos of ONE receipt, top of the receipt first."
                 if pages > 1 else "A photo of a receipt."),
    }]
    for _, data, ctype in files:
        data, ctype = await asyncio.to_thread(upright, data, ctype)
        encoded = base64.b64encode(data).decode("ascii")
        content.append({"type": "image_url",
                        "image_url": {"url": f"data:{ctype};base64,{encoded}"}})
    model = route.model
    # One entry per photo, as the engine sends: the backend's overlap check
    # counts them as pages (receipts.categorize). There is no OCR text, so
    # each entry says what read the photo instead of leaving a blank row in
    # receipt_images.
    ocr_texts = [f"(no OCR text: photo {i + 1} read directly by {model})"
                 for i in range(pages)]
    return await _run(content, ocr_texts, route)


def to_jpeg(data: bytes) -> bytes | None:
    """HEIC or AVIF re-encoded as an upright JPEG; None if unreadable."""
    try:
        with Image.open(io.BytesIO(data)) as image:
            turned = ImageOps.exif_transpose(image)
            if turned.mode not in ("RGB", "L"):
                turned = turned.convert("RGB")
            out = io.BytesIO()
            turned.save(out, format="JPEG", quality=90)
    except Exception as exc:
        logger.info("hosted scanner: could not convert photo (%s)", exc)
        return None
    return out.getvalue()


def upright(data: bytes, ctype: str) -> tuple[bytes, str]:
    """The photo turned the way it is meant to be seen.

    A phone camera writes the sensor's pixels as they fell — a portrait
    receipt shot on a Pixel arrives 4032x2268, landscape — plus an EXIF tag
    saying "rotate 90° to view". Every photo viewer obeys the tag; hosted
    vision APIs do not reliably, and a Big C receipt sent sideways had
    DeepSeek write 8,192 tokens twice without finishing an answer.

    Untouched when there is no rotation to apply, or when Pillow cannot read
    the file — the photo still goes, sideways at worst, never dropped.
    """
    try:
        with Image.open(io.BytesIO(data)) as image:
            if image.getexif().get(0x0112, 1) == 1:  # Orientation: already upright
                return data, ctype
            turned = ImageOps.exif_transpose(image)
            if turned.mode not in ("RGB", "L"):
                turned = turned.convert("RGB")
            out = io.BytesIO()
            turned.save(out, format="JPEG", quality=90)
    except Exception as exc:  # a corrupt or exotic file: send it as it came
        logger.info("backup engine: could not orient photo (%s); sent as-is", exc)
        return data, ctype
    return out.getvalue(), "image/jpeg"


async def extract_text(payload: dict, route: Route | None = None) -> EngineReply:
    """`{"text": ...}` or `{"pages": [...]}` — the engine's extract-text body."""
    pages = payload.get("pages") or [payload.get("text") or ""]
    pages = [str(p) for p in pages]
    joined = "\n\n".join(
        f"--- photo {i + 1} ---\n{p}" if len(pages) > 1 else p
        for i, p in enumerate(pages)
    )
    return await _run([{"type": "text", "text": joined}], pages, route or openrouter())


async def _run(content: list[dict], ocr_texts: list[str], route: Route) -> EngineReply:
    label = route.label
    body = {
        "model": route.model,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": content},
        ],
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "receipt", "strict": True,
                            "schema": RESPONSE_SCHEMA},
        },
        "temperature": 0,
        # A 50-item receipt is ~2,000 tokens of JSON. The cap is what a
        # runaway answer costs: 8,192 was $0.01 a time, twice, on one receipt.
        "max_tokens": route.max_tokens,
        **route.extra,
    }
    started = time.monotonic()
    models = (route.model, *route.fallback_models)
    try:
        async with _client(route) as client:
            for i, model in enumerate(models):
                body["model"] = model
                response = await client.post("/chat/completions", json=body)
                # Busy (503) or over quota (429) is about THIS model: free-tier
                # quotas are per model, and a launch-week model is turned away
                # under load while an older one answers.
                if response.status_code in (429, 503) and i < len(models) - 1:
                    logger.warning("%s %s HTTP %d; trying %s", route.provider,
                                   model, response.status_code, models[i + 1])
                    continue
                break
    except httpx.TimeoutException:
        return _error(504, f"{label} did not answer in time.")
    except httpx.HTTPError as exc:
        logger.warning("%s unreachable: %s", route.provider, exc)
        return _error(502, f"{label} could not be reached.")
    seconds = round(time.monotonic() - started, 2)

    delay = get_settings().backup_engine_delay_s
    if route.provider == "openrouter" and delay > 0:
        # After the timing above, so the log still shows the model's own speed.
        logger.info("backup engine: holding the answer %ss (BACKUP_ENGINE_DELAY_S)", delay)
        await asyncio.sleep(delay)

    if response.status_code != 200:
        return _upstream_error(response, route)
    try:
        data = response.json()
    except ValueError:
        return _error(502, f"{label} sent an unreadable reply.")
    if isinstance(data, list):
        # Gemini's compatibility layer can wrap an error object in a list.
        data = data[0] if data and isinstance(data[0], dict) else {}
    if data.get("error"):
        logger.warning("%s error in body: %s", route.provider, data["error"])
        return _error(502, f"{label} failed on this receipt.")

    choice = (data.get("choices") or [{}])[0]
    usage = data.get("usage") or {}
    meta = {
        "provider": route.provider,
        "model": data.get("model") or body["model"],
        "servedBy": data.get("provider"),
        "pages": len(ocr_texts),
        "model_seconds": seconds,
        "total_seconds": seconds,
        "prompt_tokens": usage.get("prompt_tokens"),
        "completion_tokens": usage.get("completion_tokens"),
        "reasoning_tokens": (usage.get("completion_tokens_details") or {})
        .get("reasoning_tokens"),
        "cost_usd": usage.get("cost"),
    }
    if route.provider == "gemini":
        # No per-request cost or upstream host to report: it is the user's
        # own free-tier quota.
        logger.info("own gemini key: %s, %d page(s), %ss, tokens %s+%s",
                    meta["model"], meta["pages"], seconds,
                    meta["prompt_tokens"], meta["completion_tokens"])
    else:
        logger.info(
            "backup engine: %s via %s, %d page(s), %ss, tokens %s+%s "
            "(reasoning %s), cost $%s",
            meta["model"], meta["servedBy"], meta["pages"], seconds,
            meta["prompt_tokens"], meta["completion_tokens"],
            meta["reasoning_tokens"], meta["cost_usd"],
        )

    if choice.get("finish_reason") == "length":
        # Say what the budget went on — thinking, or an answer that never
        # closed — so the next one of these explains itself.
        content = str((choice.get("message") or {}).get("content") or "")
        logger.warning("backup engine: cut off at the token cap; answer was "
                       "%d chars, ending %r", len(content), content[-200:])
        return _json(200, {"ok": False, "ocrTexts": ocr_texts, "engine": meta,
                           "error": "The receipt was too long to read in one answer."})
    answer = _parse_answer((choice.get("message") or {}).get("content"))
    if answer is None:
        return _json(200, {"ok": False, "ocrTexts": ocr_texts, "engine": meta,
                           "error": "Could not read that receipt. Try a clearer photo."})
    status_code, payload = shape(answer, ocr_texts, meta)
    return _json(status_code, payload)


def _upstream_error(response: httpx.Response, route: Route) -> EngineReply:
    """Upstream failures, translated into the engine's vocabulary: 503 means
    "the scanner is unavailable", which the app already explains — and which
    the router reads as "try the next engine"."""
    code = response.status_code
    label = route.label
    logger.warning("%s HTTP %d: %s", route.provider, code, response.text[:300])
    if code == 402:
        return _error(503, f"{label} is out of credits.")
    if code in (401, 403):
        return _error(503, f"{label} was refused." if route.provider == "gemini"
                      else f"{label}'s API key was refused.")
    if code == 429:
        # For a user's free Gemini key this is the daily or per-minute quota.
        return _error(503, f"{label} is busy or over its limit. Try again later.")
    if code == 404:
        # OpenRouter: no provider satisfies data_collection=deny +
        # require_parameters. Gemini: the configured model does not exist.
        return _error(503, f"{label} cannot serve this model right now.")
    if code == 400 and route.provider == "gemini":
        # An invalid key is a 400 on Gemini, not a 401.
        return _error(503, f"{label} rejected the request.")
    return _error(502, f"{label} failed ({code}).")


def _parse_answer(content) -> dict | None:
    """The model's JSON object. Structured output makes this exact in
    practice; the fence-stripping is for a provider that ignores it."""
    if not isinstance(content, str):
        return None
    text = content.strip()
    fenced = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", text, re.DOTALL)
    if fenced:
        text = fenced.group(1)
    try:
        answer = json.loads(text)
    except ValueError:
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            return None
        try:
            answer = json.loads(text[start:end + 1])
        except ValueError:
            return None
    return answer if isinstance(answer, dict) else None


# --------------------------------------------------------------------------
# The code layer: what the model is not trusted with
# --------------------------------------------------------------------------

def shape(answer: dict, ocr_texts: list[str], meta: dict,
          today: date | None = None) -> tuple[int, dict]:
    """The model's answer -> (status, the engine's response body)."""
    if answer.get("is_receipt") is not True:
        reason = str(answer.get("not_receipt_reason") or "").strip()
        logger.info("backup engine: not a receipt (%s)", reason[:200])
        return 422, {"detail": {"reason": "not_a_receipt",
                                "message": NOT_A_RECEIPT_MESSAGE,
                                "modelReason": reason[:300] or None}}

    tax = _money(answer.get("tax_amount")) or Decimal("0")
    items: list[dict] = []
    for raw in answer.get("items") or []:
        if not isinstance(raw, dict):
            continue
        name = str(raw.get("name") or "").strip()
        price = _money(raw.get("price"))
        # Told not to, but a VAT row in items[] would be categorized as a
        # purchase and skew every category total by the tax.
        if price is not None and _is_tax_row(name):
            tax += price
            continue
        if not name and price is None:
            continue
        items.append({"name": name, "price": _less_discount(price, raw.get("discount")),
                      **_categories(raw)})

    if not items:
        return 200, {"ok": False, "ocrTexts": ocr_texts, "engine": meta,
                     "error": "No items could be read from that receipt. "
                              "Try a clearer photo."}

    total = _money(answer.get("total_price"))
    discount = _money(answer.get("basket_discount"))
    if discount is not None and discount <= 0:
        discount = None
    prices = [i["price"] for i in items]
    tax_or_none = tax if tax > 0 else None

    # Reconcile BEFORE spreading the discount, as the engine does: afterwards
    # the items sum to the total by construction and the check says nothing.
    status = _reconcile(prices, tax_or_none, discount, total)
    if discount is not None and None not in prices:
        spread = _spread_discount(prices, discount)
        if spread is not None:
            for item, price in zip(items, spread):
                item["price"] = price

    return 200, {
        "ok": True,
        "shopName": (str(answer.get("shop_name") or "").strip() or None),
        "shopNameEn": None,
        "receiptDate": _receipt_date(answer.get("receipt_date"), today),
        "currency": "THB",
        "totalAmount": _fmt(total),
        "taxAmount": _fmt(tax_or_none),
        "basketDiscount": _fmt(discount),
        "items": [{"name": i["name"], "nameEn": None,
                   # An unreadable price still reaches the review screen, as
                   # 0.00 with reconciles:false pointing the user at it.
                   "price": _fmt(i["price"]) or "0.00",
                   "category": i["category"], "subcategory": i["subcategory"]}
                  for i in items],
        "ocrTexts": ocr_texts,
        "reconciles": status == "ok",
        "reconcileStatus": status,
        "engine": meta,
    }


_MONEY_STRIP = re.compile(r"[^\d.,\-]")


def _money(value) -> Decimal | None:
    """Lenient, like the engine's parse_price_lenient: "1,949.00", "43,50"
    (a decimal comma), 169 and "฿169" all read; anything else is None."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        text = str(value)
    elif isinstance(value, str):
        text = _MONEY_STRIP.sub("", value.strip())
    else:
        return None
    if not text:
        return None
    if "," in text and "." in text:
        text = text.replace(",", "")
    elif "," in text:
        parts = text.split(",")
        text = (text.replace(",", ".") if len(parts) == 2 and len(parts[1]) == 2
                else text.replace(",", ""))
    try:
        parsed = Decimal(text)
    except InvalidOperation:
        return None
    return parsed.quantize(_CENT, ROUND_HALF_UP) if parsed.is_finite() else None


def _less_discount(price: Decimal | None, discount) -> Decimal | None:
    """The item's price after its own discount line ("ลด ... -40.00").

    The model reads the two numbers; the subtraction is done here. Asked to
    subtract them itself, DeepSeek either thought until it ran out of tokens
    (with reasoning on) or silently skipped it (with reasoning off) on the same
    Big C receipt. A discount that would take the price below zero is a
    misread, and is ignored rather than applied — reconcile then flags it.
    """
    amount = _money(discount)
    if price is None or amount is None:
        return price
    amount = abs(amount)
    return price - amount if 0 < amount <= price else price


def _fmt(value: Decimal | None) -> str | None:
    return None if value is None else f"{value:.2f}"


def _is_tax_row(name: str) -> bool:
    lowered = name.strip().lower()
    return lowered in {"vat", "tax"} or lowered.startswith(("vat ", "tax ", "ภาษี"))


def _categories(item: dict) -> dict:
    """Validated, never repaired: anything outside the taxonomy is null, and
    a null routes to the backend's own classifier and then user review."""
    category = item.get("c")
    if category not in TAXONOMY:
        return {"category": None, "subcategory": None}
    sub = item.get("s")
    return {"category": category,
            "subcategory": sub if sub in TAXONOMY[category] else None}


def _reconcile(prices: list[Decimal | None], tax: Decimal | None,
               discount: Decimal | None, total: Decimal | None) -> str:
    """The engine's statuses. No `vat_gap`: tax is asked for explicitly here,
    so a gap the size of VAT is a missed tax line, not a signature to repair."""
    if not prices or None in prices or total is None or total <= 0:
        return "unparseable"
    expected = sum(prices, Decimal("0")) + (tax or 0) - (discount or 0)
    residual = (total - expected) / total
    if abs(residual) <= RECONCILE_TOLERANCE:
        return "ok"
    return "overcount" if residual < 0 else "unrecoverable_gap"


def _spread_discount(prices: list[Decimal], discount: Decimal) -> list[Decimal] | None:
    """Pro rata, settled by largest remainder so the result sums exactly —
    the engine's apply_basket_discount, in Decimal. None when the discount
    cannot be a real one (at or above the subtotal)."""
    subtotal = sum(prices, Decimal("0"))
    if subtotal <= 0 or discount >= subtotal:
        return None
    target = int(((subtotal - discount) * 100).to_integral_value(ROUND_HALF_UP))
    exact = [p * 100 * (subtotal - discount) / subtotal for p in prices]
    floors = [int(e) for e in exact]
    order = sorted(range(len(exact)), key=lambda i: exact[i] - floors[i], reverse=True)
    for i in range(target - sum(floors)):
        floors[order[i % len(floors)]] += 1
    return [Decimal(c) / 100 for c in floors]


def _receipt_date(value, today: date | None = None) -> str | None:
    """YYYY-MM-DD, or None. A Buddhist-era year the model failed to convert
    is converted here; a date before 2000 or in the future is declined,
    because a wrong date is silent and a null one defaults to today."""
    if not isinstance(value, str):
        return None
    match = re.fullmatch(r"\s*(\d{4})-(\d{1,2})-(\d{1,2})\s*", value)
    if not match:
        return None
    year, month, day = (int(g) for g in match.groups())
    if year >= 2400:
        year -= BUDDHIST_OFFSET
    try:
        parsed = date(year, month, day)
    except ValueError:
        return None
    today = today or date.today()
    if parsed.year < 2000 or parsed > today + timedelta(days=2):
        return None
    return parsed.isoformat()


def _json(status_code: int, payload: dict) -> EngineReply:
    return EngineReply(status_code, json.dumps(payload, ensure_ascii=False).encode(),
                       "application/json")


def _error(status_code: int, detail: str) -> EngineReply:
    return _json(status_code, {"detail": detail})
