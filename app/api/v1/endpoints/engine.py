"""`/api/v1/engine/*` — the extraction engine, reached through the backend.

Firebase-authenticated and per-user rate limited; the engine's own API key
never leaves the server. Bodies and status codes pass through untouched, so
engine/RECEIPT_API.md describes these responses exactly.

When the GPU box is off, the same requests are served by the backup engine
(services/vision_backup.py), which answers in the same contract. Only an
engine that cannot answer falls back — one that answered, even with a 422
"not a receipt" or a 413, has given its verdict and that verdict stands.

A user may also bring their own Gemini key (`X-Gemini-Key`, pasted into the
app's settings). It joins the chain on THEIR quota: first when they asked for
it as their main scanner (`X-Gemini-Primary: 1`), otherwise right after the
GPU engine and before the project's backup. Over its free-tier limit it
answers 503 like any unavailable engine, and the next one serves.
The key is used for this request and dropped — never stored, never logged.
"""

from __future__ import annotations

import logging

from dataclasses import dataclass

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from fastapi.responses import Response
from starlette.datastructures import UploadFile

from app.core.auth import CurrentUser, current_user
from app.core.ratelimit import extract_limit
from app.services import engine_proxy, vision_backup
from app.services.engine_proxy import (
    MAX_PAGES,
    MAX_UPLOAD_BYTES,
    EngineNotConfigured,
    EngineReply,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/engine", tags=["engine"])

# Sniffed from the bytes, not read from the Content-Type header. The header
# is whatever the client chose to write — Flutter's MultipartFile sends
# "application/octet-stream" when it cannot infer a type, which a header
# allowlist rejects outright (a real 415 on a real photo, found on device) —
# and a client that lies about it proves nothing either way.
_MAGIC: tuple[tuple[bytes, str], ...] = (
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"\x89PNG\r\n\x1a\n", "image/png"),
)


def _sniff(data: bytes) -> str | None:
    """The image type these bytes actually are, or None."""
    for prefix, mime in _MAGIC:
        if data.startswith(prefix):
            return mime
    # RIFF....WEBP
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    # ISO-BMFF: ....ftyp<brand>. HEIC from an iPhone, and AVIF.
    if data[4:8] == b"ftyp":
        brand = data[8:12]
        if brand in (b"heic", b"heix", b"hevc", b"hevx", b"mif1", b"msf1"):
            return "image/heic"
        if brand in (b"avif", b"avis"):
            return "image/avif"
    return None


@dataclass(frozen=True)
class OwnKey:
    """The caller's own Gemini key, if the app sent one."""
    key: str
    primary: bool


def own_key(
    x_gemini_key: str | None = Header(default=None, max_length=200),
    x_gemini_primary: str | None = Header(default=None, max_length=8),
) -> OwnKey | None:
    if not x_gemini_key or not x_gemini_key.strip():
        return None
    return OwnKey(x_gemini_key.strip(), (x_gemini_primary or "").strip() in {"1", "true"})


async def _chain_ready() -> dict:
    if vision_backup.mode() == "always":
        return await vision_backup.ready()
    local = await engine_proxy.ready()
    if local.get("ok") or not vision_backup.configured():
        return local
    return {**await vision_backup.ready(), "local": local.get("reason")}


@router.get("/ready")
async def ready(
    user: CurrentUser = Depends(current_user),
    own: OwnKey | None = Depends(own_key),
) -> dict:
    """Can the engine serve a receipt right now? Never errors — `ok: false`
    with a `reason` is the answer when it cannot. With the GPU box off and a
    backup configured, the backup's readiness is the answer, with the GPU
    engine's reason alongside as `local`.

    With the user's own key, its check rides along as `own` — the settings
    screen reads that to say whether the pasted key works — and a working
    key makes scanning available even with every engine of ours down."""
    if own is None:
        return await _chain_ready()
    mine = await vision_backup.gemini_ready(own.key)
    if own.primary and mine["ok"]:
        return {**mine, "own": mine}
    chain = await _chain_ready()
    if chain.get("ok") or not mine["ok"]:
        return {**chain, "own": mine}
    return {**mine, "own": mine, "local": chain.get("reason")}


@router.post("/extract")
async def extract(
    request: Request,
    user: CurrentUser = Depends(extract_limit.dependency()),
    own: OwnKey | None = Depends(own_key),
) -> Response:
    """Photos in (multipart, any field name, 1-5 files, capture order),
    the engine's JSON out."""
    form = await request.form()
    # multi_items, not values(): the app appends every page under the same
    # field name, and values() would keep only the last page.
    uploads = [v for _, v in form.multi_items() if isinstance(v, UploadFile)]
    if not uploads:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "No image uploaded.")
    if len(uploads) > MAX_PAGES:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, f"At most {MAX_PAGES} photos per receipt."
        )

    files: list[tuple[str, bytes, str]] = []
    for upload in uploads:
        data = await upload.read(MAX_UPLOAD_BYTES + 1)
        if len(data) > MAX_UPLOAD_BYTES:
            raise HTTPException(
                status.HTTP_413_CONTENT_TOO_LARGE,
                f"Each photo must be under {MAX_UPLOAD_BYTES // (1024 * 1024)} MB.",
            )
        sniffed = _sniff(data)
        if sniffed is None:
            raise HTTPException(
                status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                "That file is not an image the scanner can read "
                "(JPEG, PNG, WEBP, HEIC).",
            )
        # Forward the sniffed type, not the declared one, so the engine is
        # told what the bytes actually are.
        files.append((upload.filename or "page.jpg", data, sniffed))

    return await _forward(
        lambda: engine_proxy.extract(files),
        lambda: vision_backup.extract(files),
        user,
        own,
        lambda route: vision_backup.extract(files, route),
    )


@router.post("/extract-text")
async def extract_text(
    payload: dict,
    user: CurrentUser = Depends(extract_limit.dependency()),
    own: OwnKey | None = Depends(own_key),
) -> Response:
    """Caller-supplied OCR text — `{"text": ...}` or `{"pages": [...]}`."""
    if not isinstance(payload, dict) or not (payload.get("text") or payload.get("pages")):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Send `text` or `pages`.")
    return await _forward(
        lambda: engine_proxy.extract_text(payload),
        lambda: vision_backup.extract_text(payload),
        user,
        own,
        lambda route: vision_backup.extract_text(payload, route),
    )


# The GPU engine's own "I cannot serve this right now": its OCR sidecar is
# down (502), the model is loading or the queue is full (503), or generation
# timed out (504). Everything else it says is an answer about the receipt.
_ENGINE_UNAVAILABLE = {502, 503, 504}


def _engine_offline(reply: EngineReply) -> bool:
    """A reply that came from the tunnel or a sick engine, not a verdict.
    ngrok answers HTML (ERR_NGROK_3200) when no agent is connected."""
    return (reply.status_code in _ENGINE_UNAVAILABLE
            or "json" not in reply.content_type.lower())


async def _forward(local_call, backup_call, user: CurrentUser,
                   own: OwnKey | None = None, own_call=None) -> Response:
    """Try each engine in turn until one answers. The calls are thunks so the
    ones not reached are never started.

    The order is the GPU engine, then — when configured — the backup; the
    user's own Gemini key goes first if they made it their main scanner,
    else between the two. `always` skips the GPU engine.
    """
    mode = vision_backup.mode()
    mine = [] if own is None else [
        ("own", lambda: own_call(vision_backup.gemini(own.key)))]
    ours = [] if mode == "always" else [("local", local_call)]
    backup = [("backup", backup_call)] if mode in ("fallback", "always") else []
    chain = (mine + ours + backup) if own is not None and own.primary else (
        ours + mine + backup if mode != "always" else backup + mine)

    failure: HTTPException | None = None
    reply: EngineReply | None = None
    for i, (name, call) in enumerate(chain):
        last = i == len(chain) - 1
        try:
            reply = await call()
        except EngineNotConfigured:
            failure = HTTPException(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "Receipt scanning is not available: the extraction engine is not configured.",
            )
            logger.info("engine not configured; next engine serving %s", user.uid)
            reply = None
            continue
        except Exception as exc:  # httpx transport errors, timeouts
            logger.warning("%s engine unreachable for %s: %s", name, user.uid, exc)
            failure = HTTPException(
                status.HTTP_502_BAD_GATEWAY,
                "The extraction engine did not answer. It may be offline or restarting.",
            )
            reply = None
            continue
        if last or not _engine_offline(reply):
            return _respond(reply)
        logger.warning("%s engine unavailable (HTTP %d, %s); next engine serving %s",
                       name, reply.status_code, reply.content_type, user.uid)
    if reply is not None:
        return _respond(reply)
    raise failure or HTTPException(
        status.HTTP_503_SERVICE_UNAVAILABLE, "Receipt scanning is not available.")


def _respond(reply: EngineReply) -> Response:
    return Response(
        content=reply.content,
        status_code=reply.status_code,
        media_type=reply.content_type,
    )
