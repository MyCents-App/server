"""Bill splits, assignments and the notifications they emit.

Every state change and its notification happen in ONE transaction. A status
that moved without the other party being told is worse than a failed request:
the receipt looks answered to one person and untouched to the other, and
nothing in the UI would ever reconcile them.
"""

from __future__ import annotations

import logging
from decimal import Decimal, ROUND_HALF_UP

import asyncpg

from app.db import session
from app.services import push
from app.services.splits.state import (
    Action,
    Actor,
    InvalidTransition,
    Status,
    WrongActor,
    split_status_for,
    transition,
)

logger = logging.getLogger(__name__)


class SplitNotFound(Exception):
    pass


class AssignmentNotFound(Exception):
    pass


class UnknownAssignee(Exception):
    def __init__(self, email: str):
        self.email = email
        super().__init__(f"No MyCents account for {email}")


class OverAssigned(Exception):
    """More of an item has been shared out than the item costs.

    `user_expense_lines` computes the payer's line as
    `price - sum(accepted shares)` with nothing clamping it, so letting this
    through drives the payer's own history NEGATIVE and silently corrupts
    every category total the item touches. Cheaper to refuse.
    """

    def __init__(self, item_name: str, price, assigned):
        self.item_name = item_name
        self.price = price
        self.assigned = assigned
        super().__init__(
            f"{item_name}: shares total {assigned} but the item costs {price}."
        )


class ReceiptNotSplittable(Exception):
    pass


async def _user_by_email(conn, email: str) -> asyncpg.Record:
    row = await conn.fetchrow(
        "select id, email, display_name from users where lower(email) = lower($1);",
        email.strip(),
    )
    if row is None:
        # Sharing does NOT require friendship (instructions.md §7.10), but it
        # does require the person to have an account — there is nobody to
        # notify otherwise.
        raise UnknownAssignee(email)
    return row


def _item_summary(names: list[str], shown: int = 3) -> str:
    """'Coke', 'Coke and Chips', 'Coke, Chips and Ice', 'Coke, Chips, Ice
    and 2 more' — short enough for a notification line."""
    if len(names) <= 1:
        return names[0] if names else ""
    if len(names) <= shown:
        return ", ".join(names[:-1]) + " and " + names[-1]
    return ", ".join(names[:shown]) + f" and {len(names) - shown} more"


def _even_share(price: Decimal, ways: int) -> Decimal:
    """Split a price N ways to the satang.

    Rounds each share half-up, so 100.00 three ways gives 33.33 + 33.33 +
    33.33 and one satang goes unassigned. That is deliberate: inventing a
    33.34 share to make the arithmetic tidy would attribute a satang to
    someone who never agreed to it, and MyCents tracks acknowledgement rather
    than money, so nothing depends on the shares summing exactly.
    """
    return (price / ways).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


async def create(
    user_id: str, receipt_id: str | None, assignments: list
) -> str:
    """Create a split over the caller's own expense items and notify assignees.

    `receipt_id` is OPTIONAL. A split is fundamentally over ITEMS, and a
    manually entered expense has no receipt at all — `bill_splits.receipt_id`
    is nullable precisely so "split the dinner I typed in myself" is
    expressible. When a receipt is given it must be confirmed; when it is not,
    the items are validated individually.

    Ownership is checked per item either way: you can only share something you
    recorded. Without that check any user could attach an assignment to a
    stranger's expense and push a notification about it.
    """
    pushes: list[str] = []
    pool = session.get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            shop_name: str | None = None

            if receipt_id is not None:
                receipt = await conn.fetchrow(
                    "select id, shop_name, status from receipts "
                    " where id = $1::uuid and user_id = $2;",
                    receipt_id, user_id,
                )
                if receipt is None:
                    raise SplitNotFound(receipt_id)
                if receipt["status"] != "confirmed":
                    # Sharing amounts the owner has not reviewed — possibly
                    # still uncategorized — would be wrong.
                    raise ReceiptNotSplittable(
                        "Confirm the receipt before splitting it "
                        f"(status is {receipt['status']!r})."
                    )
                shop_name = receipt["shop_name"]

            wanted = {a.item_id for a in assignments}
            rows = await conn.fetch(
                """
                select ei.id, ei.name, ei.price, ei.receipt_id, r.shop_name
                  from expense_items ei
                  left join receipts r on r.id = ei.receipt_id
                 where ei.id = any($1::uuid[]) and ei.user_id = $2
                   -- a scanned item only becomes shareable once confirmed
                   and (ei.receipt_id is null or r.status = 'confirmed');
                """,
                list(wanted), user_id,
            )
            items = {str(r["id"]): r for r in rows}
            missing = wanted - set(items)
            if missing:
                raise AssignmentNotFound(
                    "Not your item, or its receipt is not confirmed: "
                    + ", ".join(sorted(missing))
                )

            # How many people share each item, so an omitted shareAmount can
            # be divided evenly.
            ways: dict[str, int] = {}
            for a in assignments:
                ways[a.item_id] = ways.get(a.item_id, 0) + 1

            # Shares must not exceed what the item cost. Counts assignments
            # ALREADY on the item — a second split over the same item is
            # possible (assignments is unique per split, not per item), so
            # checking only this request would miss the overlap.
            # 'rejectedTwice' is excluded: it is terminal-unresolved and never
            # transfers, so it does not consume any of the item's price.
            existing = await conn.fetch(
                """
                select item_id, coalesce(sum(share_amount), 0) as taken
                  from assignments
                 where item_id = any($1::uuid[])
                   and response_status <> 'rejectedTwice'
                 group by item_id;
                """,
                list(wanted),
            )
            already = {str(r["item_id"]): r["taken"] for r in existing}

            requested: dict[str, Decimal] = {}
            for a in assignments:
                item = items[a.item_id]
                amount = (
                    a.share_amount
                    if a.share_amount is not None
                    else _even_share(item["price"], ways[a.item_id])
                )
                requested[a.item_id] = requested.get(a.item_id, Decimal("0")) + amount

            for item_id, total in requested.items():
                item = items[item_id]
                combined = total + already.get(item_id, Decimal("0"))
                if combined > item["price"]:
                    raise OverAssigned(item["name"], item["price"], combined)

            split_id = await conn.fetchval(
                """
                insert into bill_splits (receipt_id, created_by, status)
                values ($1::uuid, $2, 'pending') returning id;
                """,
                receipt_id, user_id,
            )

            # Per assignee: their first assignment (what the notification
            # opens), every item name, and the total — so the one notification
            # they get names everything, not only the first item.
            per_person: dict[str, dict] = {}
            for a in assignments:
                item = items[a.item_id]
                # A manual expense has no shop; fall back to the item's own
                # name so a notification still says what it is about.
                merchant = shop_name or item["shop_name"] or item["name"]
                # No email means the share belongs to nobody: the other
                # party has no MyCents account. It is born 'discarded' —
                # there is no one to ask, so there is no exchange to have.
                assignee = (
                    None if a.assignee_email is None
                    else await _user_by_email(conn, a.assignee_email)
                )
                share = a.share_amount
                if share is None:
                    share = _even_share(item["price"], ways[a.item_id])

                if assignee is None:
                    # Separate statement because the ordinary unique
                    # constraint cannot see NULL assignees — the partial index
                    # `assignments_unique_nobody_share` is what holds here.
                    assignment_id = await conn.fetchval(
                        """
                        insert into assignments
                            (split_id, item_id, item_name, merchant_name,
                             assignee_user_id, share_amount, response_status)
                        values ($1, $2::uuid, $3, $4, null, $5, 'discarded')
                        on conflict (split_id, item_id)
                            where assignee_user_id is null
                            do update set share_amount = excluded.share_amount
                        returning id;
                        """,
                        split_id, a.item_id, item["name"], merchant, share,
                    )
                else:
                    assignment_id = await conn.fetchval(
                        """
                        insert into assignments
                            (split_id, item_id, item_name, merchant_name,
                             assignee_user_id, share_amount, response_status)
                        values ($1, $2::uuid, $3, $4, $5, $6, 'pending')
                        -- Re-sharing the same item with the same person is not
                        -- an error; keep the row rather than failing the whole
                        -- split on a duplicate tap.
                        on conflict (split_id, item_id, assignee_user_id)
                            do update set share_amount = excluded.share_amount
                        returning id;
                        """,
                        split_id, a.item_id, item["name"], merchant,
                        assignee["id"], share,
                    )

                if assignee is not None and assignee["id"] != user_id:
                    person = per_person.setdefault(assignee["id"], {
                        "assignment_id": assignment_id, "merchant": merchant,
                        "names": [], "total": Decimal("0"),
                    })
                    person["names"].append(item["name"])
                    person["total"] += share

            # One notification per person, not per item: three items shared
            # with one friend is one "Alice shared Coke, Chips and Ice with
            # you", not three pushes. It used to carry only the FIRST item's
            # name and amount, so the others looked as if they were never
            # shared. The detail screen it opens lists every item in the split
            # that is theirs.
            for recipient, person in per_person.items():
                await _notify(
                    conn, pushes,
                    recipient=recipient,
                    actor=user_id,
                    type_="splitCreated",
                    receipt_id=receipt_id,
                    assignment_id=person["assignment_id"],
                    merchant=person["merchant"],
                    summary=_item_summary(person["names"]),
                    amount=person["total"],
                )

            # Roll the split up immediately. A split made only of nobody-shares
            # is born with nothing to wait for — every row is already
            # 'discarded' — and leaving it 'pending' showed the user a
            # "Pending responses" banner over an exchange that will never
            # happen. The same call runs after every action (act_on), so this
            # is the existing rule applied one step earlier.
            statuses = [
                Status(r["response_status"])
                for r in await conn.fetch(
                    "select response_status from assignments "
                    " where split_id = $1::uuid;",
                    split_id,
                )
            ]
            await conn.execute(
                "update bill_splits set status = $2::split_status where id = $1;",
                split_id, split_status_for(statuses),
            )

    push.dispatch(pushes)
    return str(split_id)


async def _notify(
    conn,
    pushes: list[str],
    recipient: str,
    actor: str | None,
    type_: str,
    receipt_id: str | None,
    assignment_id: str | None,
    merchant: str | None,
    summary: str | None,
    amount: Decimal | None,
) -> None:
    """Insert a notification and queue its push.

    Fields are denormalized on purpose (db_plan.md §3.5): the detail view is
    then a single read, and — more importantly — the text still describes what
    actually happened even if the underlying assignment is later reassigned.

    The new id goes on `pushes` rather than straight to FCM: the caller sends
    them once the transaction commits, so a rollback never leaves the phone
    announcing something that did not happen.
    """
    notification_id = await conn.fetchval(
        """
        insert into notifications
            (user_id, type, actor_user_id, related_receipt_id,
             related_assignment_id, merchant_name, item_summary, amount)
        values ($1, $2::notification_type, $3, $4::uuid, $5::uuid, $6, $7, $8)
        returning id::text;
        """,
        recipient, type_, actor, receipt_id, assignment_id, merchant, summary, amount,
    )
    pushes.append(notification_id)


async def get(user_id: str, split_id: str) -> tuple[asyncpg.Record, list[asyncpg.Record]]:
    """A split is visible to its creator AND to anyone it assigns an item to."""
    split = await session.fetch_one(
        """
        select s.id, s.receipt_id, s.created_by, s.status, s.created_at,
               r.shop_name
          from bill_splits s
          left join receipts r on r.id = s.receipt_id
         where s.id = $1::uuid
           and (s.created_by = $2
                or exists (select 1 from assignments a
                            where a.split_id = s.id and a.assignee_user_id = $2));
        """,
        split_id, user_id,
    )
    if split is None:
        raise SplitNotFound(split_id)
    rows = await session.fetch_all(
        """
        select a.id, a.split_id, a.item_id, a.item_name, a.merchant_name,
               a.assignee_user_id, a.share_amount, a.response_status,
               a.responded_at, a.insisted_at, ei.price as item_price,
               u.email as assignee_email, u.display_name as assignee_name
          from assignments a
          -- LEFT join: a nobody-share has no user row, and an inner join
          -- would silently drop it from the split it belongs to.
          left join users u on u.id = a.assignee_user_id
          left join expense_items ei on ei.id = a.item_id
         where a.split_id = $1::uuid
         order by a.created_at, a.id;
        """,
        split_id,
    )
    return split, rows


async def get_assignment(user_id: str, assignment_id: str) -> tuple[asyncpg.Record, str]:
    """One assignment, plus the split's owner, for either participant.

    `shared_with_me` cannot serve this: it filters on
    `assignee_user_id = caller`, so it returns nothing for the person who
    CREATED the share. The assigner receives notifications about their own
    assignments (splitAccepted, splitRejectedOnce) and must be able to open
    them, which is why visibility here is "assignee OR split creator" — the
    same rule `act_on` already applies before mutating.

    Returns (row, owner_user_id). Raises AssignmentNotFound for a stranger, so
    a non-participant cannot tell an existing assignment from a made-up id.
    """
    row = await session.fetch_one(
        """
        select a.id, a.split_id, a.item_id, a.item_name, a.merchant_name,
               a.assignee_user_id, a.share_amount, a.response_status,
               a.responded_at, a.insisted_at, ei.price as item_price,
               s.created_by,
               u.email as assignee_email, u.display_name as assignee_name
          from assignments a
          join bill_splits s on s.id = a.split_id
          left join users u on u.id = a.assignee_user_id
          left join expense_items ei on ei.id = a.item_id
         where a.id = $1::uuid
           and (a.assignee_user_id = $2 or s.created_by = $2);
        """,
        assignment_id, user_id,
    )
    if row is None:
        raise AssignmentNotFound(assignment_id)
    return row, row["created_by"]


async def update_share_amount(
    user_id: str, split_id: str, assignment_id: str, amount: Decimal
) -> None:
    """Owner changes what someone's share is, and asks them again.

    The exchange restarts: the row goes back to 'pending', the previous answer
    is cleared and the assignee is notified afresh. Answering "฿40?" is not the
    same as answering "฿25?", so keeping their old reject/accept against a new
    number would be attributing a decision they never made.

    Refused for an ACCEPTED share. That amount is already in the other
    person's history, and rewriting it from here would change their totals
    without their agreement — the same rule that stops an accepted share being
    withdrawn.
    """
    pushes: list[str] = []
    pool = session.get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow(
                """
                select a.id, a.item_id, a.item_name, a.merchant_name,
                       a.assignee_user_id, a.response_status, a.share_amount,
                       s.created_by, s.receipt_id, ei.price as item_price
                  from assignments a
                  join bill_splits s on s.id = a.split_id
                  left join expense_items ei on ei.id = a.item_id
                 where a.id = $1::uuid and a.split_id = $2::uuid
                 for update of a;
                """,
                assignment_id, split_id,
            )
            if row is None:
                raise AssignmentNotFound(assignment_id)
            if row["created_by"] != user_id:
                raise WrongActor(Actor.OWNER, Action.REASSIGN)
            if row["response_status"] == "accepted":
                raise InvalidTransition(
                    Status.ACCEPTED, Action.REASSIGN,
                    "They already accepted it; the amount is in their history.",
                )

            # Same ceiling as creation: every share on the item, with this one
            # swapped for its new value, must still fit inside the price.
            others = await conn.fetchval(
                """
                select coalesce(sum(share_amount), 0) from assignments
                 where item_id = $1::uuid and id <> $2::uuid
                   and response_status <> 'rejectedTwice';
                """,
                row["item_id"], assignment_id,
            ) or Decimal("0")
            price = row["item_price"]
            if price is not None and others + amount > price:
                raise OverAssigned(row["item_name"], price, others + amount)

            # One statement, and the status decided inside it. Setting
            # 'pending' first and correcting a nobody-share afterwards trips
            # the `assignments_nobody_is_discarded` check on the way through:
            # an unassigned row is only ever allowed to be 'discarded'.
            await conn.execute(
                """
                update assignments
                   set share_amount = $2,
                       response_status = case
                           when assignee_user_id is null then 'discarded'
                           else 'pending'
                       end::response_status,
                       responded_at = null,
                       insisted_at = null
                 where id = $1::uuid;
                """,
                assignment_id, amount,
            )

            # A nobody-share has no one to ask, so nothing is sent.
            if row["assignee_user_id"] is not None and row["assignee_user_id"] != user_id:
                await _notify(
                    conn, pushes,
                    recipient=row["assignee_user_id"],
                    actor=user_id,
                    type_="splitCreated",
                    receipt_id=str(row["receipt_id"]) if row["receipt_id"] else None,
                    assignment_id=assignment_id,
                    merchant=row["merchant_name"],
                    summary=row["item_name"],
                    amount=amount,
                )

            statuses = [
                Status(r["response_status"])
                for r in await conn.fetch(
                    "select response_status from assignments where split_id = $1::uuid;",
                    split_id,
                )
            ]
            await conn.execute(
                "update bill_splits set status = $2::split_status where id = $1;",
                split_id, split_status_for(statuses),
            )

    push.dispatch(pushes)


async def get_for_receipt(user_id: str, receipt_id: str) -> str | None:
    return await session.fetch_value(
        "select id::text from bill_splits where receipt_id = $1::uuid and created_by = $2 "
        " order by created_at desc limit 1;",
        receipt_id, user_id,
    )


async def act(
    user_id: str,
    split_id: str,
    assignment_id: str,
    action: Action,
    new_assignee_email: str | None = None,
    new_share_amount: Decimal | None = None,
) -> asyncpg.Record:
    """Apply one state-machine step, emit its notification, roll up the split.

    Raises InvalidTransition / WrongActor straight from the state module so
    the rules live in exactly one place.
    """
    pushes: list[str] = []
    pool = session.get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow(
                """
                select a.id, a.split_id, a.item_id, a.assignee_user_id,
                       a.response_status, a.item_name, a.merchant_name,
                       a.share_amount, s.created_by, s.receipt_id,
                       ei.price as item_price
                  from assignments a
                  join bill_splits s on s.id = a.split_id
                  left join expense_items ei on ei.id = a.item_id
                 where a.id = $1::uuid and a.split_id = $2::uuid
                 for update of a;
                """,
                assignment_id, split_id,
            )
            if row is None:
                raise AssignmentNotFound(assignment_id)

            owner = row["created_by"]
            if user_id == row["assignee_user_id"]:
                actor = Actor.ASSIGNEE
            elif user_id == owner:
                actor = Actor.OWNER
            else:
                # Not a participant: indistinguishable from "does not exist".
                raise AssignmentNotFound(assignment_id)

            current = Status(row["response_status"])
            move = transition(current, action, actor)

            new_assignee = row["assignee_user_id"]
            if action is Action.REASSIGN:
                if not new_assignee_email:
                    raise InvalidTransition(
                        current, action, "A new assignee email is required."
                    )
                new_assignee = (await _user_by_email(conn, new_assignee_email))["id"]

            share = row["share_amount"]
            if action is Action.REASSIGN and new_share_amount is not None:
                # Same ceiling as creation and update_share_amount: every share
                # on the item, this one at its new value, must fit the price.
                others = await conn.fetchval(
                    """
                    select coalesce(sum(share_amount), 0) from assignments
                     where item_id = $1::uuid and id <> $2::uuid
                       and response_status <> 'rejectedTwice';
                    """,
                    row["item_id"], assignment_id,
                ) or Decimal("0")
                price = row["item_price"]
                if price is not None and others + new_share_amount > price:
                    raise OverAssigned(row["item_name"], price,
                                       others + new_share_amount)
                share = new_share_amount

            updated = await conn.fetchrow(
                """
                update assignments
                   set response_status  = $2::response_status,
                       assignee_user_id = $3,
                       responded_at = case when $4 then now() else responded_at end,
                       insisted_at  = case when $5 then now() else insisted_at  end,
                       share_amount = $6
                 where id = $1::uuid
                returning id, item_id, item_name, merchant_name, assignee_user_id,
                          share_amount, response_status, responded_at, insisted_at;
                """,
                assignment_id, move.to.value, new_assignee,
                action in (Action.ACCEPT, Action.REJECT),
                action is Action.INSIST,
                share,
            )

            # A discard sends nothing: `move.notify` is empty because the
            # assignee already rejected this share and has nothing left to do
            # about it. Guard on the type, not on the recipient.
            recipient = new_assignee if move.notify_target is Actor.ASSIGNEE else owner
            if move.notify and recipient and recipient != user_id:
                await _notify(
                    conn, pushes,
                    recipient=recipient,
                    actor=user_id,
                    type_=move.notify,
                    receipt_id=str(row["receipt_id"]) if row["receipt_id"] else None,
                    assignment_id=assignment_id,
                    merchant=row["merchant_name"],
                    summary=row["item_name"],
                    amount=share,
                )

            statuses = [
                Status(r["response_status"])
                for r in await conn.fetch(
                    "select response_status from assignments where split_id = $1::uuid;",
                    split_id,
                )
            ]
            new_status = split_status_for(statuses)
            previous = await conn.fetchval(
                "update bill_splits set status = $2::split_status where id = $1::uuid "
                "returning (select status from bill_splits where id = $1::uuid);",
                split_id, new_status,
            )
            # Tell the owner once, when the last outstanding item lands —
            # but NOT if this same action already notified them about this
            # assignment. Sending "unresolved" and "settled" together for one
            # rejection is two messages for one event, and "settled" reads as
            # success when in fact nothing was resolved.
            owner_already_told = move.notify_target is Actor.OWNER
            if (new_status == "settled" and previous != "settled"
                    and owner != user_id and not owner_already_told):
                await _notify(
                    conn, pushes, recipient=owner, actor=user_id, type_="splitSettled",
                    receipt_id=str(row["receipt_id"]) if row["receipt_id"] else None,
                    assignment_id=assignment_id, merchant=row["merchant_name"],
                    summary=None, amount=None,
                )

    push.dispatch(pushes)
    return updated


async def shared_with_me(user_id: str) -> list[asyncpg.Record]:
    """Assignments where the caller is on the receiving end."""
    return await session.fetch_all(
        """
        select a.id, a.split_id, a.item_id, a.item_name, a.merchant_name,
               a.assignee_user_id, a.share_amount, a.response_status,
               a.responded_at, a.insisted_at, ei.price as item_price,
               u.email as assignee_email, u.display_name as assignee_name
          from assignments a
          join users u on u.id = a.assignee_user_id
          left join expense_items ei on ei.id = a.item_id
         where a.assignee_user_id = $1
         order by a.created_at desc;
        """,
        user_id,
    )


# --------------------------------------------------------------------------
# Notifications
# --------------------------------------------------------------------------

async def list_notifications(
    user_id: str, unread_only: bool = False, limit: int = 50, offset: int = 0
) -> list[asyncpg.Record]:
    return await session.fetch_all(
        """
        select n.id, n.type, n.actor_user_id, n.related_receipt_id,
               n.related_assignment_id, n.merchant_name, n.item_summary,
               n.amount, n.is_read, n.created_at,
               u.display_name as actor_name
          from notifications n
          left join users u on u.id = n.actor_user_id
         where n.user_id = $1
           and ($2 is false or n.is_read = false)
         order by n.created_at desc
         limit $3 offset $4;
        """,
        user_id, unread_only, limit, offset,
    )


async def unread_count(user_id: str) -> int:
    return await session.fetch_value(
        "select count(*) from notifications where user_id = $1 and is_read = false;",
        user_id,
    )


async def mark_read(user_id: str, notification_id: str) -> asyncpg.Record:
    row = await session.fetch_one(
        """
        update notifications set is_read = true
         where id = $2::uuid and user_id = $1
        returning id, type, actor_user_id, related_receipt_id, related_assignment_id,
                  merchant_name, item_summary, amount, is_read, created_at;
        """,
        user_id, notification_id,
    )
    if row is None:
        raise AssignmentNotFound(notification_id)
    return row


async def mark_all_read(user_id: str) -> int:
    return await session.fetch_value(
        "with u as (update notifications set is_read = true "
        " where user_id = $1 and is_read = false returning 1) select count(*) from u;",
        user_id,
    )
