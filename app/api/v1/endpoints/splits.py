"""Bill splitting, notifications and friends.

Receipt-anchored and payment-free (instructions.md §7.10): MyCents records
who owes what for visibility. There is no "mark as paid", no balances ledger,
no wallet — and db_plan.md §3.4 deleted the old ERD's payment columns for
exactly this reason.
"""

from __future__ import annotations

from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.core.auth import CurrentUser, current_user
from app.core.ratelimit import search_limit
from app.repositories import friends as friends_repo
from app.repositories import splits as repo
from app.schemas.split import (
    AmountIn,
    AssignmentOut,
    FriendAdd,
    FriendOut,
    NotificationOut,
    ReassignIn,
    RespondIn,
    SplitCreate,
    SplitOut,
    UserSearchOut,
)
from app.services.splits.state import (
    Action,
    Actor,
    InvalidTransition,
    Status,
    WrongActor,
    TRANSITIONS,
)

router = APIRouter(tags=["splits"])


def _can_act(row, caller: str, owner: str) -> bool:
    """Whether the caller has any legal move on this assignment right now."""
    current = Status(row["response_status"])
    if caller == row["assignee_user_id"]:
        actor = Actor.ASSIGNEE
    elif caller == owner:
        actor = Actor.OWNER
    else:
        return False
    return any(
        move.actor is actor
        for (state, _), move in TRANSITIONS.items()
        if state is current
    )


def _assignment_out(row, caller: str, owner: str) -> AssignmentOut:
    return AssignmentOut(
        id=str(row["id"]),
        # Nested-resource round trip: the client is given an assignment id by
        # a notification and must PATCH /splits/{split_id}/assignments/{id}/...
        # Omitting this stranded every accept/reject/insist/reassign.
        split_id=str(row["split_id"]) if "split_id" in row and row["split_id"] else None,
        item_id=str(row["item_id"]) if row["item_id"] else None,
        item_name=row["item_name"],
        merchant_name=row["merchant_name"],
        assignee_user_id=row["assignee_user_id"],
        item_price=row["item_price"] if "item_price" in row else None,
        assignee_email=row["assignee_email"] if "assignee_email" in row else None,
        assignee_name=row["assignee_name"] if "assignee_name" in row else None,
        share_amount=row["share_amount"],
        response_status=row["response_status"],
        responded_at=row["responded_at"],
        insisted_at=row["insisted_at"],
        can_act=_can_act(row, caller, owner),
    )


async def _split_out(user_id: str, split_id: str) -> SplitOut:
    split, rows = await repo.get(user_id, split_id)
    owner = split["created_by"]
    return SplitOut(
        id=str(split["id"]),
        receipt_id=str(split["receipt_id"]) if split["receipt_id"] else None,
        created_by=owner,
        status=split["status"],
        merchant_name=split["shop_name"],
        created_at=split["created_at"],
        assignments=[_assignment_out(r, user_id, owner) for r in rows],
        total_shared=sum((r["share_amount"] for r in rows), Decimal("0")),
    )


@router.post("/splits", response_model=SplitOut, status_code=status.HTTP_201_CREATED)
async def create_split(
    payload: SplitCreate,
    user: CurrentUser = Depends(current_user),
) -> SplitOut:
    """Share items from a confirmed receipt.

    An item shared by several people is several assignments against the same
    itemId. Omit `shareAmount` to divide the item's price evenly among them.
    """
    try:
        split_id = await repo.create(user.uid, payload.receipt_id, payload.assignments)
    except repo.SplitNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Receipt not found.")
    except repo.ReceiptNotSplittable as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc))
    except repo.UnknownAssignee as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"{exc.email} has no MyCents account, so they cannot be notified.",
        )
    except repo.AssignmentNotFound as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc))
    except repo.OverAssigned as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc))
    return await _split_out(user.uid, split_id)


@router.get("/splits/shared-with-me", response_model=list[AssignmentOut])
async def shared_with_me(user: CurrentUser = Depends(current_user)) -> list[AssignmentOut]:
    """Items other people have shared with the caller."""
    rows = await repo.shared_with_me(user.uid)
    # The caller is the assignee on every row here, so owner is irrelevant to
    # can_act; pass a sentinel that can never equal a Firebase UID.
    return [_assignment_out(r, user.uid, "") for r in rows]


@router.get("/assignments/{assignment_id}", response_model=AssignmentOut)
async def get_assignment(
    assignment_id: str, user: CurrentUser = Depends(current_user)
) -> AssignmentOut:
    """One assignment, for either side of the share.

    Both participants get notifications pointing at an assignment id, but only
    the assignee's rows appear in `/splits/shared-with-me`. Without this route
    the ASSIGNER cannot open their own notification at all.
    """
    try:
        row, owner = await repo.get_assignment(user.uid, assignment_id)
    except repo.AssignmentNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Assignment not found.")
    return _assignment_out(row, user.uid, owner)


@router.get("/splits/{split_id}", response_model=SplitOut)
async def get_split(
    split_id: str, user: CurrentUser = Depends(current_user)
) -> SplitOut:
    try:
        return await _split_out(user.uid, split_id)
    except repo.SplitNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Split not found.")


@router.get("/receipts/{receipt_id}/split", response_model=SplitOut)
async def split_for_receipt(
    receipt_id: str, user: CurrentUser = Depends(current_user)
) -> SplitOut:
    split_id = await repo.get_for_receipt(user.uid, receipt_id)
    if split_id is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No split for that receipt.")
    return await _split_out(user.uid, split_id)


async def _act(user_id: str, split_id: str, aid: str, action: Action, email=None,
               share_amount=None):
    try:
        row = await repo.act(user_id, split_id, aid, action, email, share_amount)
    except repo.AssignmentNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Assignment not found.")
    except repo.OverAssigned as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc))
    except repo.UnknownAssignee as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND,
                            f"{exc.email} has no MyCents account.")
    except WrongActor as exc:
        raise HTTPException(status.HTTP_403_FORBIDDEN, str(exc))
    except InvalidTransition as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc))
    return AssignmentOut(
        id=str(row["id"]),
        # Nested-resource round trip: the client is given an assignment id by
        # a notification and must PATCH /splits/{split_id}/assignments/{id}/...
        # Omitting this stranded every accept/reject/insist/reassign.
        split_id=str(row["split_id"]) if "split_id" in row and row["split_id"] else None,
        item_id=str(row["item_id"]) if row["item_id"] else None,
        item_name=row["item_name"],
        merchant_name=row["merchant_name"],
        assignee_user_id=row["assignee_user_id"],
        item_price=row["item_price"] if "item_price" in row else None,
        share_amount=row["share_amount"],
        response_status=row["response_status"],
        responded_at=row["responded_at"],
        insisted_at=row["insisted_at"],
    )


@router.patch("/splits/{split_id}/assignments/{assignment_id}/respond",
              response_model=AssignmentOut)
async def respond(
    split_id: str, assignment_id: str, payload: RespondIn,
    user: CurrentUser = Depends(current_user),
) -> AssignmentOut:
    """Assignee accepts or rejects. A second rejection is terminal."""
    action = Action.ACCEPT if payload.action == "accept" else Action.REJECT
    return await _act(user.uid, split_id, assignment_id, action)


@router.patch("/splits/{split_id}/assignments/{assignment_id}/insist",
              response_model=AssignmentOut)
async def insist(
    split_id: str, assignment_id: str,
    user: CurrentUser = Depends(current_user),
) -> AssignmentOut:
    """Owner's "I'm confident, please look again" after a first rejection."""
    return await _act(user.uid, split_id, assignment_id, Action.INSIST)


@router.patch("/splits/{split_id}/assignments/{assignment_id}/amount",
              response_model=AssignmentOut)
async def update_amount(
    split_id: str, assignment_id: str, payload: AmountIn,
    user: CurrentUser = Depends(current_user),
) -> AssignmentOut:
    """Owner changes someone's share and asks them again.

    The row returns to 'pending' and the assignee is re-notified: a person who
    declined ฿40 has not declined ฿25, and carrying their old answer over to a
    new number would credit them with a decision they never made.
    """
    try:
        await repo.update_share_amount(
            user.uid, split_id, assignment_id, payload.share_amount
        )
    except repo.AssignmentNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Assignment not found.")
    except repo.OverAssigned as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc))
    except WrongActor as exc:
        raise HTTPException(status.HTTP_403_FORBIDDEN, str(exc))
    except InvalidTransition as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc))
    row, owner = await repo.get_assignment(user.uid, assignment_id)
    return _assignment_out(row, user.uid, owner)


@router.patch("/splits/{split_id}/assignments/{assignment_id}/discard",
              response_model=AssignmentOut)
async def discard(
    split_id: str, assignment_id: str,
    user: CurrentUser = Depends(current_user),
) -> AssignmentOut:
    """Owner's "not theirs, and not mine either" after a rejection.

    The amount comes off the payer's spending and lands in nobody's. Only
    reachable from `rejectedOnce` / `rejectedTwice`: while an assignment is
    still pending the assignee has not answered, and writing it off then would
    turn a question into an assertion.
    """
    return await _act(user.uid, split_id, assignment_id, Action.DISCARD)


@router.patch("/splits/{split_id}/assignments/{assignment_id}/reassign",
              response_model=AssignmentOut)
async def reassign(
    split_id: str, assignment_id: str, payload: ReassignIn,
    user: CurrentUser = Depends(current_user),
) -> AssignmentOut:
    """Owner's "I made a mistake" — hand the item to someone else, optionally
    for a different amount (`shareAmount`)."""
    return await _act(user.uid, split_id, assignment_id, Action.REASSIGN,
                      payload.assignee_email, payload.share_amount)


# --------------------------------------------------------------------------
# Notifications
# --------------------------------------------------------------------------

@router.get("/notifications", response_model=list[NotificationOut])
async def list_notifications(
    unread_only: bool = Query(False, alias="unreadOnly"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    user: CurrentUser = Depends(current_user),
) -> list[NotificationOut]:
    rows = await repo.list_notifications(user.uid, unread_only, limit, offset)
    return [
        NotificationOut(
            id=str(r["id"]), type=r["type"], actor_user_id=r["actor_user_id"],
            actor_name=r["actor_name"],
            related_receipt_id=str(r["related_receipt_id"]) if r["related_receipt_id"] else None,
            related_assignment_id=str(r["related_assignment_id"]) if r["related_assignment_id"] else None,
            merchant_name=r["merchant_name"], item_summary=r["item_summary"],
            amount=r["amount"], is_read=r["is_read"], created_at=r["created_at"],
        )
        for r in rows
    ]


@router.get("/notifications/unread-count")
async def notifications_unread_count(
    user: CurrentUser = Depends(current_user),
) -> dict:
    """Drives the bottom-nav badge; cheap enough to poll."""
    return {"unread": await repo.unread_count(user.uid)}


@router.patch("/notifications/{notification_id}/read", response_model=NotificationOut)
async def mark_read(
    notification_id: str, user: CurrentUser = Depends(current_user)
) -> NotificationOut:
    try:
        r = await repo.mark_read(user.uid, notification_id)
    except repo.AssignmentNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Notification not found.")
    return NotificationOut(
        id=str(r["id"]), type=r["type"], actor_user_id=r["actor_user_id"],
        related_receipt_id=str(r["related_receipt_id"]) if r["related_receipt_id"] else None,
        related_assignment_id=str(r["related_assignment_id"]) if r["related_assignment_id"] else None,
        merchant_name=r["merchant_name"], item_summary=r["item_summary"],
        amount=r["amount"], is_read=r["is_read"], created_at=r["created_at"],
    )


@router.post("/notifications/read-all")
async def mark_all_read(user: CurrentUser = Depends(current_user)) -> dict:
    return {"marked": await repo.mark_all_read(user.uid)}


# --------------------------------------------------------------------------
# Friends
# --------------------------------------------------------------------------

@router.get("/friends", response_model=list[FriendOut])
async def list_friends(user: CurrentUser = Depends(current_user)) -> list[FriendOut]:
    return [
        FriendOut(id=str(r["id"]), user_id=r["user_id"], email=r["email"],
                  display_name=r["display_name"], avatar_url=r["avatar_url"],
                  status=r["status"])
        for r in await friends_repo.list_friends(user.uid)
    ]


@router.post("/friends", response_model=FriendOut, status_code=status.HTTP_201_CREATED)
async def add_friend(
    payload: FriendAdd, user: CurrentUser = Depends(current_user)
) -> FriendOut:
    try:
        r = await friends_repo.add(user.uid, payload.email)
    except friends_repo.UserNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND,
                            f"No MyCents account for {payload.email}.")
    except friends_repo.CannotFriendSelf:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT,
                            "You cannot add yourself as a friend.")
    return FriendOut(id=str(r["id"]), user_id=r["user_id"], email=r["email"],
                     display_name=r["display_name"], avatar_url=r["avatar_url"],
                     status=r["status"])


@router.delete("/friends/{friendship_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_friend(
    friendship_id: str, user: CurrentUser = Depends(current_user)
) -> None:
    try:
        await friends_repo.remove(user.uid, friendship_id)
    except friends_repo.UserNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Friendship not found.")


@router.get("/users/search", response_model=UserSearchOut)
async def search_users(
    email: str = Query(max_length=320),
    user: CurrentUser = Depends(search_limit.dependency()),
) -> UserSearchOut:
    """Resolve someone by email for a one-off share.

    Exact-match on email only — never a partial or name search. A directory
    that answers prefixes would let any account enumerate every user, and the
    only thing sharing actually needs is "does this address have an account".
    """
    row = await friends_repo.search_by_email(email)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND,
                            f"No MyCents account for {email}.")
    return UserSearchOut(user_id=row["id"], email=row["email"],
                         display_name=row["display_name"],
                         avatar_url=row["avatar_url"])
