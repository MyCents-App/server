"""Firebase ID token verification.

Firebase Auth is the identity provider and Supabase Auth is not used, so
there is no separate session or JWT system: the Firebase token IS the session
(docs/backend_plan.md §1). `users.id` is the Firebase UID verbatim.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

import firebase_admin
from fastapi import Depends, HTTPException, Request, status
from fastapi.concurrency import run_in_threadpool
from firebase_admin import auth as firebase_auth
from firebase_admin import credentials

from app.core import iden
from app.core.config import Settings, get_settings

logger = logging.getLogger(__name__)

_app: firebase_admin.App | None = None

# Used only when AUTH_DEV_BYPASS is on. Deliberately not a real-looking UID.
DEV_UID = "dev-local-user"
DEV_EMAIL = "dev@localhost"


@dataclass(frozen=True)
class CurrentUser:
    """The verified caller. `uid` is the Firebase UID and the users.id value."""
    uid: str
    email: str | None
    name: str | None = None
    picture: str | None = None
    email_verified: bool = False
    is_dev_bypass: bool = False


def init_firebase() -> None:
    """Initialize the Admin SDK once, at startup, so a bad or missing
    service-account file fails loudly on boot rather than on the first
    authenticated request."""
    global _app
    if _app is not None:
        return

    settings = get_settings()
    if settings.auth_dev_bypass:
        logger.warning("AUTH_DEV_BYPASS is ON — Firebase Admin not initialized")
        return

    path = settings.google_application_credentials
    if not path.exists():
        raise RuntimeError(
            f"Firebase service account not found at {path}. "
            "Download it from the Firebase console (Project settings -> "
            "Service accounts -> Generate new private key) and set "
            "GOOGLE_APPLICATION_CREDENTIALS in server/.env."
        )

    _app = firebase_admin.initialize_app(credentials.Certificate(str(path)))
    logger.info("firebase admin initialized (project=%s)", settings.firebase_project_id)


def _bearer_token(request: Request) -> str:
    header = request.headers.get("Authorization") or ""
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or malformed Authorization header (expected 'Bearer <id-token>').",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return token.strip()


async def current_user(
    request: Request,
    settings: Settings = Depends(get_settings),
) -> CurrentUser:
    """FastAPI dependency: verify the Firebase ID token on the request."""
    if settings.auth_dev_bypass:
        if settings.is_production:
            # Belt and braces: config.py cannot stop someone setting both, but
            # this can, and it fails closed.
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="AUTH_DEV_BYPASS must never be enabled in production.",
            )
        return CurrentUser(uid=DEV_UID, email=DEV_EMAIL, name="Dev User", is_dev_bypass=True)

    token = _bearer_token(request)

    # Optional second provider (IDEN, OpenID Connect). Inert unless
    # IDEN_ISSUER and IDEN_CLIENT_ID are set; any token that does not claim
    # IDEN as its issuer falls through to the Firebase path below, unchanged.
    if iden.is_iden_token(token, settings):
        who = await iden.verify(token, settings)
        return CurrentUser(
            uid=who.uid,
            email=who.email,
            name=who.name,
            picture=who.picture,
            email_verified=who.email_verified,
        )

    # verify_id_token is synchronous and does blocking I/O the first time it
    # fetches Google's public keys (they are cached afterwards). Off the event
    # loop it goes.
    try:
        claims = await run_in_threadpool(firebase_auth.verify_id_token, token)
    except firebase_auth.ExpiredIdTokenError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Firebase ID token has expired — refresh it and retry.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    except firebase_auth.RevokedIdTokenError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Firebase ID token has been revoked.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    except (firebase_auth.InvalidIdTokenError, ValueError) as exc:
        logger.info("rejected token: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid Firebase ID token.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    uid = claims.get("uid") or claims.get("sub")
    if not uid:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token carries no uid.",
        )

    return CurrentUser(
        uid=uid,
        email=claims.get("email"),
        name=claims.get("name"),
        picture=claims.get("picture"),
        email_verified=bool(claims.get("email_verified")),
    )
