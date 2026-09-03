"""friendships + user lookup.

Friending is a convenience shortcut, NOT a gate on sharing. backend_plan.md
§2 settles this: "leaning toward... just resolve the user by email without
any Friendship row at all". The Flutter UI already works that way
(instructions.md §7.10: "No friendship required to add someone"), so
splits.py resolves assignees by email directly and never consults this table.
What friendships buy is a short list to pick from next time.
"""

from __future__ import annotations

import asyncpg

from app.db import session


class UserNotFound(Exception):
    pass


class CannotFriendSelf(Exception):
    pass


async def search_by_email(email: str) -> asyncpg.Record | None:
    return await session.fetch_one(
        "select id, email, display_name, avatar_url from users "
        " where lower(email) = lower($1);",
        email.strip(),
    )


async def list_friends(user_id: str) -> list[asyncpg.Record]:
    """Both directions in one list.

    A friendship is stored as a single directed row, but it is undirected in
    meaning — if Alice added Bob, Bob's list must show Alice too, or the two
    of them see different worlds.
    """
    return await session.fetch_all(
        """
        select f.id, f.status,
               u.id as user_id, u.email, u.display_name, u.avatar_url
          from friendships f
          join users u on u.id = case when f.requester_id = $1
                                      then f.addressee_id else f.requester_id end
         where (f.requester_id = $1 or f.addressee_id = $1)
           and f.status <> 'declined'
         order by u.display_name nulls last, u.email;
        """,
        user_id,
    )


async def add(user_id: str, email: str) -> asyncpg.Record:
    other = await search_by_email(email)
    if other is None:
        raise UserNotFound(email)
    if other["id"] == user_id:
        raise CannotFriendSelf(email)

    # 'accepted' immediately: the product has no friend-request approval
    # step, and inventing one would strand every share behind an inbox the
    # UI does not render.
    await session.fetch_value(
        """
        insert into friendships (requester_id, addressee_id, status)
        values ($1, $2, 'accepted')
        on conflict (requester_id, addressee_id) do update set status = 'accepted'
        returning id;
        """,
        user_id, other["id"],
    )
    rows = await list_friends(user_id)
    for r in rows:
        if r["user_id"] == other["id"]:
            return r
    raise UserNotFound(email)


async def remove(user_id: str, friendship_id: str) -> None:
    deleted = await session.fetch_value(
        "delete from friendships where id = $2::uuid "
        " and (requester_id = $1 or addressee_id = $1) returning 1;",
        user_id, friendship_id,
    )
    if deleted is None:
        raise UserNotFound(friendship_id)
