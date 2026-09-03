"""Regression tests for the users upsert.

These run against a real PostgreSQL, because the behaviour under test IS the
SQL — an `on conflict do update` coalesce whose argument order is easy to get
backwards and impossible to check without executing it. Mocking the database
would test nothing.

Point MYCENTS_TEST_DSN at a throwaway database with migrations applied:

    docker run -d --rm --name mycents-test -e POSTGRES_PASSWORD=test \
        -e POSTGRES_DB=mycents -p 55432:5432 postgres:17
    psql "$DSN" -f db/migrations/0001_init.sql
    MYCENTS_TEST_DSN=postgresql://postgres:test@127.0.0.1:55432/mycents uv run pytest

Skipped when unset, so the suite stays runnable without Docker.
"""

from __future__ import annotations

import os

import asyncpg
import pytest

DSN = os.environ.get("MYCENTS_TEST_DSN")

pytestmark = pytest.mark.skipif(
    not DSN, reason="MYCENTS_TEST_DSN not set (needs a throwaway Postgres)"
)

# Kept byte-identical to app/repositories/users.py::_UPSERT. If that query
# changes, this must change with it — that is the point of the test.
UPSERT = """
insert into users (id, email, display_name, avatar_url)
values ($1, $2, $3, $4)
on conflict (id) do update
   set email        = excluded.email,
       display_name = coalesce(users.display_name, excluded.display_name),
       avatar_url   = coalesce(users.avatar_url,   excluded.avatar_url)
returning id, email, display_name, avatar_url;
"""

UID = "test-upsert-uid"


@pytest.fixture
async def conn():
    c = await asyncpg.connect(DSN)
    await c.execute("delete from users where id = $1;", UID)
    try:
        yield c
    finally:
        await c.execute("delete from users where id = $1;", UID)
        await c.close()


async def test_first_call_creates_the_row(conn):
    row = await conn.fetchrow(UPSERT, UID, "a@example.com", "Google Name", "http://pic")
    assert row["id"] == UID
    assert row["display_name"] == "Google Name"
    assert row["avatar_url"] == "http://pic"


async def test_token_does_not_clobber_a_user_edit(conn):
    """The bug this file exists for.

    GET /me upserts on every call, so if the token's display_name won, a name
    the user set in Account Settings would revert on the next app launch.
    """
    await conn.fetchrow(UPSERT, UID, "a@example.com", "Google Name", None)
    await conn.execute("update users set display_name = $2 where id = $1;", UID, "Chosen Name")

    row = await conn.fetchrow(UPSERT, UID, "a@example.com", "Google Name", None)
    assert row["display_name"] == "Chosen Name", "token overwrote the user's own edit"


async def test_null_is_backfilled_from_the_token(conn):
    """The other direction: a column still null SHOULD take the token's value,
    so a user who never customized still gets their Google name and avatar."""
    await conn.fetchrow(UPSERT, UID, "a@example.com", None, None)
    row = await conn.fetchrow(UPSERT, UID, "a@example.com", "Google Name", "http://pic")
    assert row["display_name"] == "Google Name"
    assert row["avatar_url"] == "http://pic"


async def test_email_always_tracks_the_token(conn):
    """Email is the exception: it is the authenticated identity and the key
    friends resolve each other by, so it must follow the token."""
    await conn.fetchrow(UPSERT, UID, "old@example.com", "N", None)
    row = await conn.fetchrow(UPSERT, UID, "new@example.com", "N", None)
    assert row["email"] == "new@example.com"


async def test_duplicate_email_under_a_different_uid_is_rejected(conn):
    """users_email_lower_uniq is on lower(email); the repository turns this
    into a 409 rather than a 500."""
    await conn.fetchrow(UPSERT, UID, "dup@example.com", "N", None)
    other = "test-upsert-uid-2"
    await conn.execute("delete from users where id = $1;", other)
    try:
        with pytest.raises(asyncpg.UniqueViolationError):
            await conn.fetchrow(UPSERT, other, "DUP@Example.com", "N", None)
    finally:
        await conn.execute("delete from users where id = $1;", other)
