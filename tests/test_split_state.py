"""The assignment state machine (docs/backend_plan.md §5).

Pure logic, no database. This is the piece where a mistake is least visible
and most damaging: a wrong actor rule lets someone accept an expense on
another person's behalf, and a missing terminal check lets a settled item
quietly change after both parties think it is done.
"""

from __future__ import annotations

import pytest

from app.services.splits.state import (
    Action,
    Actor,
    InvalidTransition,
    Status,
    TRANSITIONS,
    WrongActor,
    is_terminal,
    split_status_for,
    transition,
)


class TestHappyPath:
    def test_assignee_accepts(self):
        move = transition(Status.PENDING, Action.ACCEPT, Actor.ASSIGNEE)
        assert move.to is Status.ACCEPTED
        assert move.notify == "splitAccepted"
        assert move.notify_target is Actor.OWNER

    def test_assignee_rejects_once(self):
        move = transition(Status.PENDING, Action.REJECT, Actor.ASSIGNEE)
        assert move.to is Status.REJECTED_ONCE
        assert move.notify == "splitRejectedOnce"


class TestTwoRoundExchange:
    def test_owner_insists_after_rejection(self):
        move = transition(Status.REJECTED_ONCE, Action.INSIST, Actor.OWNER)
        assert move.to is Status.INSISTED
        assert move.notify_target is Actor.ASSIGNEE

    def test_owner_reassigns_back_to_pending(self):
        move = transition(Status.REJECTED_ONCE, Action.REASSIGN, Actor.OWNER)
        assert move.to is Status.PENDING

    def test_second_rejection_closes_the_exchange(self):
        """Ends the two-round exchange. NOT `is_terminal` since 0007: the
        assignee is done, but the owner can still discard the share rather
        than be forced to carry a cost they say is not theirs."""
        from app.services.splits.state import EXCHANGE_CLOSED

        move = transition(Status.INSISTED, Action.REJECT, Actor.ASSIGNEE)
        assert move.to is Status.REJECTED_TWICE
        assert move.notify == "splitUnresolved"
        assert move.to in EXCHANGE_CLOSED
        assert not is_terminal(move.to)

    def test_assignee_may_still_accept_after_being_insisted_at(self):
        move = transition(Status.INSISTED, Action.ACCEPT, Actor.ASSIGNEE)
        assert move.to is Status.ACCEPTED


class TestActorRules:
    """Who may do what. The whole point of separating owner from assignee."""

    def test_assignee_cannot_insist(self):
        with pytest.raises(WrongActor):
            transition(Status.REJECTED_ONCE, Action.INSIST, Actor.ASSIGNEE)

    def test_assignee_cannot_reassign(self):
        with pytest.raises(WrongActor):
            transition(Status.REJECTED_ONCE, Action.REASSIGN, Actor.ASSIGNEE)

    def test_owner_cannot_accept_on_the_assignees_behalf(self):
        # Otherwise the owner could unilaterally book an expense against
        # someone else's history.
        with pytest.raises(WrongActor):
            transition(Status.PENDING, Action.ACCEPT, Actor.OWNER)

    def test_owner_cannot_reject_for_the_assignee(self):
        with pytest.raises(WrongActor):
            transition(Status.PENDING, Action.REJECT, Actor.OWNER)


class TestTerminalStates:
    @pytest.mark.parametrize("terminal", [Status.ACCEPTED, Status.DISCARDED])
    @pytest.mark.parametrize("action", list(Action))
    @pytest.mark.parametrize("actor", list(Actor))
    def test_nothing_moves_a_terminal_assignment(self, terminal, action, actor):
        """Accepted and discarded are final for everyone. Moving out of either
        would change what a month cost after both parties stopped looking."""
        with pytest.raises(InvalidTransition):
            transition(terminal, action, actor)

    @pytest.mark.parametrize("action", list(Action))
    @pytest.mark.parametrize("actor", list(Actor))
    def test_rejected_twice_allows_only_an_owner_discard(self, action, actor):
        allowed = action is Action.DISCARD and actor is Actor.OWNER
        if allowed:
            move = transition(Status.REJECTED_TWICE, action, actor)
            assert move.to is Status.DISCARDED
        else:
            with pytest.raises((InvalidTransition, WrongActor)):
                transition(Status.REJECTED_TWICE, action, actor)

    def test_error_explains_why(self):
        with pytest.raises(InvalidTransition) as exc:
            transition(Status.ACCEPTED, Action.REJECT, Actor.ASSIGNEE)
        assert "already been resolved" in str(exc.value)

    def test_closed_exchange_error_points_at_discard(self):
        with pytest.raises(InvalidTransition) as exc:
            transition(Status.REJECTED_TWICE, Action.INSIST, Actor.OWNER)
        assert "discarded" in str(exc.value)


class TestInvalidCombinations:
    def test_cannot_insist_on_a_pending_assignment(self):
        # Insisting only makes sense as a reply to a rejection.
        with pytest.raises(InvalidTransition):
            transition(Status.PENDING, Action.INSIST, Actor.OWNER)

    def test_cannot_insist_twice(self):
        with pytest.raises(InvalidTransition):
            transition(Status.INSISTED, Action.INSIST, Actor.OWNER)

    def test_owner_may_reassign_while_still_pending(self):
        # Noticed the mistake before the assignee replied.
        move = transition(Status.PENDING, Action.REASSIGN, Actor.OWNER)
        assert move.to is Status.PENDING


class TestSplitRollup:
    def test_empty_split_is_draft(self):
        assert split_status_for([]) == "draft"

    def test_any_outstanding_keeps_it_pending(self):
        assert split_status_for([Status.ACCEPTED, Status.PENDING]) == "pending"
        assert split_status_for([Status.ACCEPTED, Status.INSISTED]) == "pending"
        assert split_status_for([Status.REJECTED_ONCE]) == "pending"

    def test_all_accepted_is_settled(self):
        assert split_status_for([Status.ACCEPTED, Status.ACCEPTED]) == "settled"

    def test_unresolved_still_counts_as_settled(self):
        # Nothing further can happen to a twice-rejected item, so leaving the
        # split 'pending' forever would show the user a task they cannot do.
        assert split_status_for([Status.ACCEPTED, Status.REJECTED_TWICE]) == "settled"
        assert split_status_for([Status.REJECTED_TWICE]) == "settled"


class TestTableIntegrity:
    def test_every_notifying_transition_names_a_target(self):
        """`notify` and `notify_target` are set together or not at all."""
        for move in TRANSITIONS.values():
            if move.notify is not None:
                assert move.notify and move.notify_target

    def test_only_discard_stays_silent(self):
        """Silence is a deliberate property of exactly one action. If a new
        transition stops notifying, that should be a decision, not a typo."""
        silent = {
            action for (_, action), move in TRANSITIONS.items()
            if move.notify is None
        }
        assert silent == {Action.DISCARD}

    def test_notification_types_match_the_database_enum(self):
        # notification_type in migration 0001. A value not in this set would
        # fail at insert time, inside the transaction that moved the status.
        allowed = {
            "splitCreated", "splitAccepted", "splitRejected", "splitRejectedOnce",
            "splitInsisted", "splitUnresolved", "splitSettled", "friendRequest",
        }
        for move in TRANSITIONS.values():
            if move.notify is not None:
                assert move.notify in allowed, move.notify

    def test_nothing_moves_out_of_a_truly_terminal_state(self):
        """TERMINAL means "cannot change". `rejectedTwice` is deliberately NOT
        in it — see the note in state.py — but accepted and discarded are, and
        a transition out of either would mean money moving after both parties
        consider the matter closed."""
        for (state, _), _move in TRANSITIONS.items():
            assert not is_terminal(state), f"{state} must not be a source state"

    def test_rejected_twice_is_closed_but_still_discardable(self):
        from app.services.splits.state import EXCHANGE_CLOSED

        assert Status.REJECTED_TWICE in EXCHANGE_CLOSED
        assert not is_terminal(Status.REJECTED_TWICE)
        assert (Status.REJECTED_TWICE, Action.DISCARD) in TRANSITIONS
