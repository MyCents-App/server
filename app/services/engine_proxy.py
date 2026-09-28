"""The backend's side of the extraction engine: forwards, never interprets.

Why a proxy at all. The engine sits behind a public tunnel and is protected
by one shared API key. The app used to carry that key, compiled in with
`--dart-define`, which means anyone who unzips the APK owns the GPU: free
inference, or eight junk uploads to fill the queue and 503 every real user.
Routing through here puts the key on the server, where it already lived in
`.env`, and puts every extract behind a Firebase identity that can be rate
limited per account.

The cost is the photo crossing the network twice (phone -> here -> engine).
Receipts are a few MB; the engine itself takes 3-6 s. Fine.

What the EXTRACTION path deliberately does NOT do: parse or validate the
engine's answer. The response body and status go back to the app verbatim,
so the contract in engine/RECEIPT_API.md stays the engine's to define, and
the app's existing error handling (ok:false, 413 on a too-long receipt, HTML
from a dead tunnel) keeps working unchanged.

`categorize()` is the exception, and for a reason: its caller is the
categorization pipeline, not the app. It needs labels or nothing, so every
failure collapses to None and the pipeline treats it as the stage declining.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

import httpx

from app.core.config import get_settings

logger = logging.getLogger(__name__)

# Mirrors engine/config.py. Enforced here too so a bad upload is refused
# before it costs a tunnel round-trip.
MAX_PAGES = 5
MAX_UPLOAD_BYTES = 25 * 1024 * 1024

# ngrok's free plan answers browser-looking requests with an HTML page
# unless told not to. The header is harmless on any other tunnel.
_TUNNEL_HEADERS = {"ngrok-skip-browser-warning": "1"}


@dataclass(frozen=True)
class EngineReply:
    status_code: int
    content: bytes
    content_type: str


class EngineNotConfigured(Exception):
    """ENGINE_URL is empty — the GPU box is off or this is a mock run."""


def configured() -> bool:
    return bool(get_settings().engine_url.strip())


def _client() -> httpx.AsyncClient:
    settings = get_settings()
    if not settings.engine_url.strip():
        raise EngineNotConfigured
    headers = dict(_TUNNEL_HEADERS)
    if settings.engine_api_key:
        headers["X-API-Key"] = settings.engine_api_key
    return httpx.AsyncClient(
        base_url=settings.engine_url.rstrip("/"),
        headers=headers,
        timeout=httpx.Timeout(settings.engine_timeout_s, connect=15.0),
    )


async def ready() -> dict:
    """The engine's /ready, or an honest stand-in when it cannot be asked.

    Always a dict with `ok`, never an exception: the capture screen calls
    this to decide what to tell the user, and "unreachable" is an answer.
    """
    if not configured():
        return {"ok": False, "reason": "engine not configured"}
    try:
        async with _client() as client:
            response = await client.get("/ready", timeout=20.0)
    except httpx.HTTPError as exc:
        logger.info("engine /ready unreachable: %s", exc)
        return {"ok": False, "reason": "engine unreachable"}
    try:
        body = response.json()
    except ValueError:
        # The tunnel with nothing behind it (ERR_NGROK_3200) answers HTML.
        return {"ok": False, "reason": "engine offline (non-JSON reply)"}
    if not isinstance(body, dict):
        return {"ok": False, "reason": "unexpected reply"}
    body.setdefault("ok", response.status_code == 200)
    return body


async def extract(files: list[tuple[str, bytes, str]]) -> EngineReply:
    """Forward photos (filename, bytes, content-type), in the order given.

    Order is load-bearing: the engine stitches pages in the order received.
    """
    async with _client() as client:
        response = await client.post(
            "/v1/extract",
            files=[("files", (name, data, ctype)) for name, data, ctype in files],
        )
    return _reply(response)


async def categorize(shop_name: str | None, items: list[dict]) -> list[dict] | None:
    """Label one receipt's unresolved items. None means "no answer".

    Unlike extract/extract_text, this one INTERPRETS the reply, because the
    caller is the pipeline rather than the app: it needs labels or nothing.
    Every failure — engine off, unreachable, overloaded, model declined,
    malformed — is the same None, and the pipeline treats it as the stage
    declining, which it already knows how to do.

    `items` are {"name": str, "name_en": str | None} in receipt order; the
    reply is positional and validated to the same length.
    """
    if not configured() or not items:
        return None
    payload = {
        "shopName": shop_name,
        "items": [{"name": i["name"], "nameEn": i.get("name_en")} for i in items],
    }
    try:
        async with _client() as client:
            response = await client.post("/v1/categorize", json=payload)
    except httpx.HTTPError as exc:
        logger.info("categorize unreachable: %s", exc)
        return None
    if response.status_code != 200:
        logger.info("categorize returned %s", response.status_code)
        return None
    try:
        body = response.json()
    except ValueError:
        return None
    if not isinstance(body, dict) or not body.get("ok"):
        return None
    labels = body.get("items")
    # Positional contract: anything other than one entry per item sent is
    # unusable, and guessing which is which would be worse than declining.
    if not isinstance(labels, list) or len(labels) != len(items):
        logger.warning("categorize returned %s labels for %s items",
                       len(labels) if isinstance(labels, list) else "?", len(items))
        return None
    return labels


async def extract_text(payload: dict) -> EngineReply:
    async with _client() as client:
        response = await client.post("/v1/extract-text", json=payload)
    return _reply(response)


def _reply(response: httpx.Response) -> EngineReply:
    return EngineReply(
        status_code=response.status_code,
        content=response.content,
        content_type=response.headers.get("content-type", "application/octet-stream"),
    )
