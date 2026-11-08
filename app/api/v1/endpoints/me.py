"""The current user. The smallest slice that proves the whole auth path:
Flutter -> Firebase ID token -> verification -> a real row in Postgres."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status

from app.core import iden
from app.core.auth import CurrentUser, current_user
from app.repositories import users as users_repo
from app.schemas.user import DeviceTokenIn, UserOut, UserUpdate

router = APIRouter(prefix="/me", tags=["me"])


def _to_out(record) -> UserOut:
    return UserOut(
        uid=record["id"],
        email=record["email"],
        display_name=record["display_name"],
        avatar_url=record["avatar_url"],
        currency=record["currency"],
        monthly_budget=record["monthly_budget"],
        created_at=record["created_at"],
    )


@router.get("", response_model=UserOut)
async def read_me(user: CurrentUser = Depends(current_user)) -> UserOut:
    """Return the caller's profile, creating the row on first sight.

    Upsert rather than plain select: this is the app's first authenticated
    call after Google sign-in, so it doubles as registration. Every later
    endpoint can then assume a users row exists for a valid token, which
    matters because receipts/expense_items/assignments all FK to it.
    """
    try:
        record = await users_repo.upsert_from_token(user)
    except users_repo.EmailAlreadyLinked as exc:
        if user.uid.startswith(iden.UID_PREFIX):
            # IDEN accounts are kept separate from Google ones, never merged
            # by email — so the same address on both is a conflict, not a link.
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"{exc} already has a MyCents account through Google sign-in. "
                    "Use Continue with Google for that account."
                ),
            )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"The address {exc} is already linked to a different account. "
                "This usually means the Firebase account was deleted and "
                "recreated; the old row must be reconciled first."
            ),
        )
    return _to_out(record)


@router.patch("", response_model=UserOut)
async def update_me(
    payload: UserUpdate,
    user: CurrentUser = Depends(current_user),
) -> UserOut:
    """Update the editable profile fields.

    Null means "leave unchanged", not "clear" — the repository coalesces. The
    Flutter Account Settings screen is a "coming soon" stub today
    (App/mycents_app/progress.md), so this is the endpoint it will bind to.
    """
    record = await users_repo.update_profile(
        user.uid,
        payload.display_name,
        payload.avatar_url,
        payload.monthly_budget,
    )
    if record is None:
        # Only reachable if the row vanished between auth and update.
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No profile for this account yet — call GET /api/v1/me first.",
        )
    return _to_out(record)


@router.put("/device-token", status_code=status.HTTP_204_NO_CONTENT)
async def register_device_token(
    payload: DeviceTokenIn,
    user: CurrentUser = Depends(current_user),
) -> None:
    """Remember where to push this user's notifications.

    The app calls it on every launch and whenever FCM rotates the token, so
    a missed call heals itself on the next start.
    """
    await users_repo.save_device_token(user.uid, payload.token, payload.platform)


@router.delete("/device-token", status_code=status.HTTP_204_NO_CONTENT)
async def unregister_device_token(
    payload: DeviceTokenIn,
    user: CurrentUser = Depends(current_user),
) -> None:
    """Stop pushing to this phone. Called on sign-out."""
    await users_repo.delete_device_token(user.uid, payload.token)
