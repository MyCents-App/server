"""IDEN sign-in: a second, optional identity provider next to Firebase.

Firebase stays the default and its path in auth.py is unchanged. IDEN (an
OpenID Connect provider, e.g. https://iden.live) is accepted ALONGSIDE it,
and only when IDEN_ISSUER and IDEN_CLIENT_ID are both set. A request comes
here when its token's *unverified* `iss` equals IDEN_ISSUER; that read only
picks the verifier, it grants nothing — everything below is checked against
IDEN's signing keys.

What the app sends is the IDEN **access token** (not the ID token, which IDEN
addresses to the app and says must never be used as an API credential). The
app is a self-registered "Continue with IDEN" client asking only for
`openid profile email offline_access`, so IDEN addresses the token to itself
(`aud` = the issuer) and stamps the requesting app in `client_id`. Checked:

- `typ: at+jwt`, RS256 signature against IDEN's JWKS (refetched on an
  unknown `kid`, so a key rotation needs no redeploy), `iss`, `exp`.
- `aud` contains the issuer and `client_id` == IDEN_CLIENT_ID. The second is
  what pins the token to *this* app: a token IDEN minted for any other
  application is refused, however valid.
- `auth_time` present — a person signed in. client_credentials tokens have
  none and are refused: there is nobody to own receipts.

Validation is offline. The one call to IDEN is `/oauth2/userinfo`, because
access tokens carry no email or name; it is cached per subject.

Identity mapping: `users.id` = "iden_" + IDEN `sub`. The prefix keeps IDEN
accounts apart from Firebase UIDs (28 alphanumerics, no underscore), so the
two can never collide. An email IDEN has not verified is NOT used — email is
unique here and is how friends find each other, so an unverified address
could squat on someone else's. Such accounts get a placeholder instead.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

import httpx
import jwt
from fastapi import HTTPException, status
from fastapi.concurrency import run_in_threadpool

from app.core.config import Settings

logger = logging.getLogger(__name__)

UID_PREFIX = "iden_"
_ACCESS_TOKEN_TYPES = {"at+jwt", "application/at+jwt"}
# Cloudflare (in front of iden.live) rejects urllib's default User-Agent.
_HEADERS = {"User-Agent": "mycents-server (+iden-oidc)"}
_USERINFO_TTL_S = 600
_LEEWAY_S = 30

# sub -> (fetched_at, claims)
_userinfo_cache: dict[str, tuple[float, dict[str, Any]]] = {}


@dataclass(frozen=True)
class IdenIdentity:
    uid: str
    email: str | None
    name: str | None
    picture: str | None
    email_verified: bool


def issuer(settings: Settings) -> str:
    return settings.iden_issuer.strip().rstrip("/")


def enabled(settings: Settings) -> bool:
    return bool(issuer(settings) and settings.iden_client_id.strip())


def is_iden_token(token: str, settings: Settings) -> bool:
    """Routing only: does this token *claim* to come from IDEN? Unverified."""
    if not enabled(settings):
        return False
    try:
        claims = jwt.decode(token, options={"verify_signature": False})
    except jwt.PyJWTError:
        return False
    return str(claims.get("iss", "")).rstrip("/") == issuer(settings)


@lru_cache(maxsize=4)
def _jwks_client(jwks_uri: str) -> jwt.PyJWKClient:
    return jwt.PyJWKClient(jwks_uri, cache_jwk_set=True, lifespan=3600, headers=_HEADERS)


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


def _verify_sync(token: str, settings: Settings) -> dict[str, Any]:
    iss = issuer(settings)
    header = jwt.get_unverified_header(token)
    if str(header.get("typ", "")).lower() not in _ACCESS_TOKEN_TYPES:
        # Most likely the app sent its ID token by mistake.
        raise _unauthorized("Not an IDEN access token (expected typ at+jwt).")

    key = _jwks_client(f"{iss}/.well-known/jwks.json").get_signing_key_from_jwt(token)
    claims = jwt.decode(
        token,
        key.key,
        algorithms=["RS256"],
        issuer=iss,
        audience=iss,
        leeway=_LEEWAY_S,
        options={"require": ["exp", "iat", "sub", "aud", "iss"]},
    )
    if claims.get("client_id") != settings.iden_client_id.strip():
        raise _unauthorized("IDEN token was issued to a different application.")
    if not claims.get("auth_time"):
        raise _unauthorized("IDEN token has no signed-in person behind it.")
    return claims


async def _userinfo(token: str, sub: str, settings: Settings) -> dict[str, Any]:
    hit = _userinfo_cache.get(sub)
    if hit and time.monotonic() - hit[0] < _USERINFO_TTL_S:
        return hit[1]
    try:
        async with httpx.AsyncClient(timeout=10, headers=_HEADERS) as client:
            resp = await client.get(
                f"{issuer(settings)}/oauth2/userinfo",
                headers={"Authorization": f"Bearer {token}"},
            )
    except httpx.HTTPError as exc:
        logger.warning("iden userinfo unreachable: %s", exc)
        if hit:  # stale beats failing a request we have already verified
            return hit[1]
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "IDEN is unreachable.") from exc
    if resp.status_code == 401:
        raise _unauthorized("IDEN rejected the token (revoked or expired).")
    if resp.status_code != 200:
        if hit:
            return hit[1]
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, f"IDEN userinfo failed ({resp.status_code}).")
    info = resp.json()
    if info.get("sub") != sub:
        raise _unauthorized("IDEN userinfo does not match the token subject.")
    _userinfo_cache[sub] = (time.monotonic(), info)
    return info


async def verify(token: str, settings: Settings) -> IdenIdentity:
    """Verify an IDEN access token and describe the person behind it."""
    try:
        claims = await run_in_threadpool(_verify_sync, token, settings)
    except HTTPException:
        raise
    except jwt.ExpiredSignatureError:
        raise _unauthorized("IDEN access token has expired — refresh it and retry.")
    except jwt.PyJWKClientConnectionError as exc:
        logger.warning("iden jwks unreachable: %s", exc)
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "IDEN is unreachable.") from exc
    except jwt.PyJWTError as exc:
        logger.info("rejected iden token: %s", exc)
        raise _unauthorized("Invalid IDEN access token.")

    sub = str(claims["sub"])
    info = await _userinfo(token, sub, settings)
    verified = bool(info.get("email_verified"))
    return IdenIdentity(
        uid=UID_PREFIX + sub,
        email=info.get("email") if verified else None,
        name=info.get("name") or info.get("preferred_username"),
        picture=info.get("picture"),
        email_verified=verified,
    )
