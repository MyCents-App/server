"""`/api/v1/engine/*` — the extraction engine, reached through the backend.

Firebase-authenticated and per-user rate limited; the engine's own API key
never leaves the server. Bodies and status codes pass through untouched, so
engine/RECEIPT_API.md describes these responses exactly.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import Response
from starlette.datastructures import UploadFile

from app.core.auth import CurrentUser, current_user
from app.core.ratelimit import extract_limit
from app.services import engine_proxy
from app.services.engine_proxy import MAX_PAGES, MAX_UPLOAD_BYTES, EngineNotConfigured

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


@router.get("/ready")
async def ready(user: CurrentUser = Depends(current_user)) -> dict:
    """Can the engine serve a receipt right now? Never errors — `ok: false`
    with a `reason` is the answer when it cannot."""
    return await engine_proxy.ready()


@router.post("/extract")
async def extract(
    request: Request,
    user: CurrentUser = Depends(extract_limit.dependency()),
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

    return await _forward(engine_proxy.extract(files), user)


@router.post("/extract-text")
async def extract_text(
    payload: dict,
    user: CurrentUser = Depends(extract_limit.dependency()),
) -> Response:
    """Caller-supplied OCR text — `{"text": ...}` or `{"pages": [...]}`."""
    if not isinstance(payload, dict) or not (payload.get("text") or payload.get("pages")):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Send `text` or `pages`.")
    return await _forward(engine_proxy.extract_text(payload), user)


async def _forward(call, user: CurrentUser) -> Response:
    try:
        reply = await call
    except EngineNotConfigured:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Receipt scanning is not available: the extraction engine is not configured.",
        )
    except Exception as exc:  # httpx transport errors, timeouts
        logger.warning("engine unreachable for %s: %s", user.uid, exc)
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY,
            "The extraction engine did not answer. It may be offline or restarting.",
        )
    return Response(
        content=reply.content,
        status_code=reply.status_code,
        media_type=reply.content_type,
    )
