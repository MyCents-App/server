"""The assignment response state machine (docs/backend_plan.md §5).

    pending
      -> accepted                          [terminal, success]
      -> rejectedOnce
           -> (owner: reassign)  -> pending, new assignee
           -> (owner: insist)    -> insisted
    insisted
      -> accepted                          [terminal, success]
      -> rejectedTwice                     [terminal, unresolved]

    rejectedOnce | rejectedTwice
      -> (owner: discard)  -> discarded    [terminal, nobody's]

Two rounds, then it stops. A second rejection is final and the item is simply
left unresolved — the spec's "we can't resolve that anymore, letting it slip".
MyCents tracks acknowledgement, not money, so there is nothing to settle and
nothing to chase.

The transitions live here as data rather than as `if` statements scattered
through the endpoint handlers, because two different actors drive them (the
assignee responds; the owner insists or reassigns) and the rule about WHO may
do WHAT is exactly the kind of thing that rots when it is expressed five
times in five places.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class Status(str, Enum):
    """Mirrors the response_status enum verbatim (db_plan.md §5 keeps the
    Dart spelling so no mapping layer is needed)."""
    PENDING = "pending"
    ACCEPTED = "accepted"
    REJECTED_ONCE = "rejectedOnce"
    INSISTED = "insisted"
    REJECTED_TWICE = "rejectedTwice"
    DISCARDED = "discarded"
    """Nobody's. The payer declared this share was not their own consumption
    and no one accepted it, so it counts against neither side (0007)."""


class Action(str, Enum):
    ACCEPT = "accept"
    REJECT = "reject"
    INSIST = "insist"
    REASSIGN = "reassign"
    DISCARD = "discard"


class Actor(str, Enum):
    ASSIGNEE = "assignee"   # the person the item was shared with
    OWNER = "owner"         # whoever created the split


# `rejectedTwice` used to be listed as terminal, and 0007 showed that
# "terminal" was doing two different jobs:
#
#   * nothing can EVER change this row again        -> TERMINAL
#   * the assignee has no move left, so the split
#     can be rolled up as settled                   -> EXCHANGE_CLOSED
#
# Those coincided until the owner gained the ability to discard a share the
# assignee had already refused twice. A twice-rejected assignment is finished
# as far as the assignee is concerned, but the owner can still write it off.
TERMINAL = frozenset({Status.ACCEPTED, Status.DISCARDED})

EXCHANGE_CLOSED = frozenset(
    {Status.ACCEPTED, Status.REJECTED_TWICE, Status.DISCARDED}
)


@dataclass(frozen=True)
class Transition:
    to: Status
    actor: Actor
    notify: str | None
    """notification_type sent when this transition fires, or None to send
    nothing. Only `discard` sends nothing: the assignee already refused the
    share, so telling them their refusal was accepted is noise about a row
    that has left their life."""
    notify_target: Actor
    """Who receives that notification. Meaningless when `notify` is None."""


# (current status, action) -> transition
TRANSITIONS: dict[tuple[Status, Action], Transition] = {
    (Status.PENDING, Action.ACCEPT): Transition(
        Status.ACCEPTED, Actor.ASSIGNEE, "splitAccepted", Actor.OWNER),
    (Status.PENDING, Action.REJECT): Transition(
        Status.REJECTED_ONCE, Actor.ASSIGNEE, "splitRejectedOnce", Actor.OWNER),

    # After a first rejection the ball is with the owner: correct the mistake
    # (reassign) or stand by it (insist).
    (Status.REJECTED_ONCE, Action.INSIST): Transition(
        Status.INSISTED, Actor.OWNER, "splitInsisted", Actor.ASSIGNEE),
    (Status.REJECTED_ONCE, Action.REASSIGN): Transition(
        Status.PENDING, Actor.OWNER, "splitCreated", Actor.ASSIGNEE),

    (Status.INSISTED, Action.ACCEPT): Transition(
        Status.ACCEPTED, Actor.ASSIGNEE, "splitAccepted", Actor.OWNER),
    (Status.INSISTED, Action.REJECT): Transition(
        Status.REJECTED_TWICE, Actor.ASSIGNEE, "splitUnresolved", Actor.OWNER),
}

# Discarding: "not theirs, and not mine either."
#
# Only after a rejection. While an assignment is still `pending` the assignee
# has not answered, and letting the owner write the amount off unilaterally
# would turn a question into an assertion. `rejectedTwice` is reachable even
# though it is TERMINAL — `transition()` consults TRANSITIONS before it
# consults TERMINAL, and being able to discard the exchange's dead end is the
# whole reason this action exists.
#
# No notification. The assignee already said no; telling them "your rejection
# was accepted" is noise about a row that has left their life entirely.
TRANSITIONS[(Status.REJECTED_ONCE, Action.DISCARD)] = Transition(
    Status.DISCARDED, Actor.OWNER, None, Actor.OWNER)
TRANSITIONS[(Status.REJECTED_TWICE, Action.DISCARD)] = Transition(
    Status.DISCARDED, Actor.OWNER, None, Actor.OWNER)

# Reassigning is also allowed while an item is still pending — the owner
# noticed the mistake before the assignee got round to answering. It targets
# a different person, so the old row's outcome is irrelevant.
TRANSITIONS[(Status.PENDING, Action.REASSIGN)] = Transition(
    Status.PENDING, Actor.OWNER, "splitCreated", Actor.ASSIGNEE)


class InvalidTransition(Exception):
    def __init__(self, status: Status, action: Action, reason: str = ""):
        self.status, self.action = status, action
        detail = f"Cannot {action.value} an assignment that is {status.value}."
        if reason:
            detail += " " + reason
        super().__init__(detail)


class WrongActor(Exception):
    def __init__(self, required: Actor, action: Action):
        self.required = required
        super().__init__(
            f"Only the {required.value} may {action.value} this assignment."
        )


def transition(current: Status, action: Action, actor: Actor) -> Transition:
    """Validate and resolve one step. Raises rather than returning None so a
    caller cannot accidentally treat "not allowed" as "no change"."""
    move = TRANSITIONS.get((current, action))
    if move is None:
        reason = ""
        if current in TERMINAL:
            reason = "It has already been resolved and cannot change."
        elif current in EXCHANGE_CLOSED:
            reason = "The exchange is over; it can only be discarded now."
        raise InvalidTransition(current, action, reason)
    if move.actor is not actor:
        raise WrongActor(move.actor, action)
    return move


def is_terminal(status: Status) -> bool:
    return status in TERMINAL


def split_status_for(statuses: list[Status]) -> str:
    """Roll assignment states up into the split's own status.

    'settled' means every assignment reached a terminal state — accepted OR
    twice-rejected. An unresolved item still counts as done: nothing further
    can happen to it, and leaving the split forever 'pending' would show the
    user a task they cannot complete.
    """
    if not statuses:
        return "draft"
    # EXCHANGE_CLOSED, not TERMINAL: a twice-rejected share still allows the
    # owner one move (discard), but there is nothing the SPLIT is waiting for,
    # and leaving it 'pending' forever would show the user a task they cannot
    # complete.
    if all(s in EXCHANGE_CLOSED for s in statuses):
        return "settled"
    return "pending"
