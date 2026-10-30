"""users table access."""

from __future__ import annotations

import asyncpg

from app.core.auth import CurrentUser
from app.db import session

# The Flutter client never creates a user explicitly: the first authenticated
# request after a Google sign-in lands here and the row appears. That keeps
# the client from needing a separate registration round-trip, and means a
# valid Firebase token always has a users row behind it by the time any
# foreign key needs one.
_UPSERT = """
insert into users (id, email, display_name, avatar_url)
values ($1, $2, $3, $4)
on conflict (id) do update
   set email        = excluded.email,
       -- Stored value wins; the token only BACKFILLS a null. Argument order
       -- matters and the obvious spelling is wrong: with
       -- coalesce(excluded.x, users.x) the Google account's name overwrites
       -- the user's own edit on every launch, because GET /me upserts on
       -- every call. Renaming yourself in Account Settings would silently
       -- revert. Verified: PATCH then GET used to lose the new name.
       --
       -- Email is exempt — it is the identity Firebase authenticated and the
       -- key friends look each other up by, so it always tracks the token.
       display_name = coalesce(users.display_name, excluded.display_name),
       avatar_url   = coalesce(users.avatar_url,   excluded.avatar_url)
returning id, email, display_name, avatar_url, currency, monthly_budget, created_at;
"""

_SELECT = """
select id, email, display_name, avatar_url, currency, monthly_budget, created_at
  from users
 where id = $1;
"""

_UPDATE = """
update users
   set display_name   = coalesce($2, display_name),
       avatar_url     = coalesce($3, avatar_url),
       monthly_budget = coalesce($4, monthly_budget)
 where id = $1
returning id, email, display_name, avatar_url, currency, monthly_budget, created_at;
"""


class EmailAlreadyLinked(Exception):
    """Another Firebase UID already owns this email address."""


async def upsert_from_token(user: CurrentUser) -> asyncpg.Record:
    """Create or refresh the users row backing a verified token."""
    # users.email is NOT NULL. A Google sign-in always carries one; a token
    # without it (e.g. phone auth, were it ever enabled) would otherwise fail
    # with a bare constraint violation, so synthesize a stable placeholder.
    email = user.email or f"{user.uid}@no-email.firebase"
    try:
        record = await session.fetch_one(
            _UPSERT, user.uid, email, user.name, user.picture
        )
    except asyncpg.UniqueViolationError as exc:
        # users_email_lower_uniq: the same address under a different UID.
        # Real cause is usually a Firebase account deleted and recreated.
        raise EmailAlreadyLinked(email) from exc
    assert record is not None  # RETURNING on an upsert always yields a row
    return record


async def get(uid: str) -> asyncpg.Record | None:
    return await session.fetch_one(_SELECT, uid)


async def update_profile(
    uid: str,
    display_name: str | None,
    avatar_url: str | None,
    monthly_budget: object | None,
) -> asyncpg.Record | None:
    return await session.fetch_one(_UPDATE, uid, display_name, avatar_url, monthly_budget)


# Upsert on the token: when another account signs in on the same phone the
# row moves to it, so the previous account stops getting this phone's pushes.
_SAVE_TOKEN = """
insert into device_tokens (token, user_id, platform)
values ($1, $2, $3)
on conflict (token) do update
   set user_id = excluded.user_id,
       platform = excluded.platform,
       updated_at = now()
returning token;
"""


async def save_device_token(uid: str, token: str, platform: str) -> None:
    await session.fetch_value(_SAVE_TOKEN, token, uid, platform)


async def delete_device_token(uid: str, token: str) -> None:
    # Scoped to the caller: knowing a token is not enough to unregister
    # somebody else's phone.
    await session.fetch_value(
        "with d as (delete from device_tokens where token = $1 and user_id = $2 "
        "returning 1) select count(*) from d;",
        token, uid,
    )
