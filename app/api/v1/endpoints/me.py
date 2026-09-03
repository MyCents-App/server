"""The current user. The smallest slice that proves the whole auth path:
Flutter -> Firebase ID token -> verification -> a real row in Postgres."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status

from app.core.auth import CurrentUser, current_user
from app.repositories import users as users_repo
from app.schemas.user import UserOut, UserUpdate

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
