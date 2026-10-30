"""Bill split, assignment and notification schemas."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field


class AssignmentIn(BaseModel):
    """One (item, assignee) share. An item shared by N people is N of these
    against the same itemId — the shape db_plan.md §3.3 chose precisely so
    that "item 2 - person A & B shared" is expressible at all."""

    model_config = ConfigDict(populate_by_name=True)

    item_id: str = Field(alias="itemId")
    assignee_email: str | None = Field(
        default=None, alias="assigneeEmail", max_length=320
    )
    """Omit for a share that belongs to NOBODY.

    The other party does not use MyCents, so there is no account to assign to
    and nobody to notify — but the amount still has to come off the payer, or
    they carry a cost they did not incur. Such a share is created already
    `discarded` (0007); there is no exchange to have."""
    share_amount: Decimal | None = Field(default=None, alias="shareAmount", ge=0)
    """Omit to split the item's price evenly across everyone assigned to it."""


class AmountIn(BaseModel):
    """Change what one person's share of an item is."""

    model_config = ConfigDict(populate_by_name=True)

    share_amount: Decimal = Field(alias="shareAmount", ge=0)


class SplitCreate(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    # Optional: a split is over ITEMS. A manually entered expense has no
    # receipt, and bill_splits.receipt_id is nullable so that case works.
    receipt_id: str | None = Field(default=None, alias="receiptId")
    assignments: list[AssignmentIn] = Field(min_length=1)


class AssignmentOut(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: str
    split_id: str | None = Field(default=None, serialization_alias="splitId")
    """The split this assignment belongs to.

    The respond/insist/reassign endpoints are nested under a split, but a
    client only ever holds an ASSIGNMENT id — it arrives from a notification.
    Without this field there is no way back to the split, so every action on a
    shared item is unreachable. See the note in `_assignment_out`.
    """
    item_id: str | None = Field(default=None, serialization_alias="itemId")
    item_name: str | None = Field(default=None, serialization_alias="itemName")
    merchant_name: str | None = Field(default=None, serialization_alias="merchantName")
    assignee_user_id: str | None = Field(
        default=None, serialization_alias="assigneeUserId"
    )
    """NULL for a share that belongs to nobody (0007). Declaring this
    non-nullable made the whole split fail to serialize once such a row
    existed — the client got a 500 instead of a summary."""
    item_price: Decimal | None = Field(
        default=None, serialization_alias="itemPrice"
    )
    """What the whole item cost, so a client can show the payer's own
    remainder (price minus every share) without a second fetch."""
    assignee_email: str | None = Field(default=None, serialization_alias="assigneeEmail")
    assignee_name: str | None = Field(default=None, serialization_alias="assigneeName")
    share_amount: Decimal = Field(serialization_alias="shareAmount")
    response_status: str = Field(serialization_alias="responseStatus")
    responded_at: datetime | None = Field(default=None, serialization_alias="respondedAt")
    insisted_at: datetime | None = Field(default=None, serialization_alias="insistedAt")
    can_act: bool = Field(default=False, serialization_alias="canAct")
    """Whether the CALLER may act on this row right now. Saves every client
    re-deriving the actor rules and disagreeing about which buttons to show."""


class SplitOut(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: str
    receipt_id: str | None = Field(default=None, serialization_alias="receiptId")
    created_by: str = Field(serialization_alias="createdBy")
    status: str
    merchant_name: str | None = Field(default=None, serialization_alias="merchantName")
    created_at: datetime = Field(serialization_alias="createdAt")
    assignments: list[AssignmentOut] = Field(default_factory=list)
    total_shared: Decimal = Field(default=Decimal("0"), serialization_alias="totalShared")


class RespondIn(BaseModel):
    action: str = Field(pattern="^(accept|reject)$")


class ReassignIn(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    assignee_email: str = Field(alias="assigneeEmail", max_length=320)
    # Optional new amount, set in the same step: the new person is asked once,
    # about the right number, rather than told twice.
    share_amount: Decimal | None = Field(default=None, alias="shareAmount", ge=0)


class NotificationOut(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: str
    type: str
    actor_user_id: str | None = Field(default=None, serialization_alias="actorUserId")
    actor_name: str | None = Field(default=None, serialization_alias="actorName")
    related_receipt_id: str | None = Field(default=None, serialization_alias="relatedReceiptId")
    related_assignment_id: str | None = Field(default=None, serialization_alias="relatedAssignmentId")
    merchant_name: str | None = Field(default=None, serialization_alias="merchantName")
    item_summary: str | None = Field(default=None, serialization_alias="itemSummary")
    amount: Decimal | None = None
    is_read: bool = Field(default=False, serialization_alias="isRead")
    created_at: datetime = Field(serialization_alias="createdAt")


class FriendOut(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: str
    user_id: str = Field(serialization_alias="userId")
    email: str
    display_name: str | None = Field(default=None, serialization_alias="displayName")
    avatar_url: str | None = Field(default=None, serialization_alias="avatarUrl")
    status: str


class FriendAdd(BaseModel):
    email: str = Field(max_length=320)


class UserSearchOut(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    user_id: str = Field(serialization_alias="userId")
    email: str
    display_name: str | None = Field(default=None, serialization_alias="displayName")
    avatar_url: str | None = Field(default=None, serialization_alias="avatarUrl")
