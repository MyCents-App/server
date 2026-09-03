"""`AssignmentOut` must carry the split its assignment belongs to.

Why this has its own test: the assignment ACTION endpoints are nested under a
split —

    PATCH /splits/{split_id}/assignments/{assignment_id}/respond

— but a client only ever holds an *assignment* id, because that is what a
notification gives it. If the serialized assignment omits `splitId` there is
no route back to the split, and every accept / reject / insist / reassign is
unreachable. The failure is quiet: the app built '/api/v1/splits//assignments
/...', which collapses to the collection route and returns **405 Method Not
Allowed** — an error that looks like a routing mistake rather than a missing
field.

Nothing else covered this. The state machine is tested as pure logic, and the
endpoints were exercised with a split id already in hand.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

import pytest

from app.api.v1.endpoints.splits import _assignment_out
from app.schemas.split import AssignmentOut


def _row(**overrides) -> dict:
    row = {
        "id": "11111111-1111-1111-1111-111111111111",
        "split_id": "22222222-2222-2222-2222-222222222222",
        "item_id": "33333333-3333-3333-3333-333333333333",
        "item_name": "ชาไทย",
        "merchant_name": "MIXUE",
        "assignee_user_id": "firebase-uid-assignee",
        "assignee_email": "milo@example.com",
        "assignee_name": "Milo",
        "share_amount": Decimal("45.00"),
        "response_status": "pending",
        "responded_at": None,
        "insisted_at": None,
    }
    row.update(overrides)
    return row


class TestSplitIdIsCarried:
    def test_present_on_the_wire(self):
        out = _assignment_out(_row(), caller="firebase-uid-assignee", owner="owner-uid")
        assert out.split_id == "22222222-2222-2222-2222-222222222222"

    def test_serializes_as_camelCase_splitId(self):
        """The Flutter mapper reads `json['splitId']`, not `split_id`."""
        out = _assignment_out(_row(), caller="firebase-uid-assignee", owner="owner-uid")
        assert "splitId" in out.model_dump(by_alias=True)

    def test_field_exists_on_the_schema(self):
        assert "split_id" in AssignmentOut.model_fields

    def test_survives_a_row_without_the_column(self):
        """`_assignment_out` is fed from more than one query; a row missing the
        column must not raise, it must serialize null."""
        row = _row()
        del row["split_id"]
        out = _assignment_out(row, caller="firebase-uid-assignee", owner="owner-uid")
        assert out.split_id is None


class TestQueriesSelectIt:
    """The serializer can only carry what the SQL selects."""

    @pytest.mark.parametrize("func_name", ["get", "shared_with_me"])
    def test_assignment_query_selects_split_id(self, func_name):
        import inspect

        from app.repositories import splits as repo

        sql = inspect.getsource(getattr(repo, func_name))
        assert "a.split_id" in sql, (
            f"repo.{func_name}() does not select a.split_id, so every "
            "assignment it returns strands the client with no route to the "
            "split"
        )


class TestAssignmentIsReachableByBothParties:
    """`GET /assignments/{id}` exists because `/splits/shared-with-me` cannot
    serve the assigner.

    `shared_with_me` filters on `assignee_user_id = caller`. The person who
    CREATED a share is never in their own result, yet they receive
    `splitAccepted` and `splitRejectedOnce` notifications pointing at exactly
    those assignment ids. Resolving an assignment by scanning that list threw
    a client-side 404 every time the assigner opened one of their own
    notifications, and stranded insist/reassign for the same reason.
    """

    def test_route_is_registered(self):
        from app.api.v1.endpoints.splits import router

        paths = {r.path for r in router.routes}
        assert "/assignments/{assignment_id}" in paths

    def test_visibility_covers_creator_as_well_as_assignee(self):
        """The SQL must admit the split's creator, not only the assignee."""
        import inspect

        from app.repositories import splits as repo

        sql = inspect.getsource(repo.get_assignment)
        assert "a.assignee_user_id = $2" in sql
        assert "s.created_by = $2" in sql, (
            "get_assignment() must be visible to the split's creator, or the "
            "assigner cannot open their own notification"
        )

    def test_shared_with_me_is_assignee_only(self):
        """Guards the premise: if this ever widens, the bug's shape changes."""
        import inspect

        from app.repositories import splits as repo

        assert "a.assignee_user_id = $1" in inspect.getsource(repo.shared_with_me)


class TestPartialShares:
    """You can give someone part of an item: ฿40 of a ฿100 dish, ฿60 stays
    with the payer. `AssignmentIn.share_amount` is optional and only falls
    back to an even split when omitted, so the wire format already allowed
    this — what was missing was a guard on the total.

    Over-assigning matters because `user_expense_lines` computes the payer's
    line as `price - sum(shares)` with nothing clamping it. Sharing ฿150 of a
    ฿100 item silently gives the payer a NEGATIVE line, which then corrupts
    every category total and period summary that item appears in.
    """

    def test_share_amount_is_optional_on_the_schema(self):
        from app.schemas.split import AssignmentIn

        field = AssignmentIn.model_fields["share_amount"]
        assert field.default is None, "omitting shareAmount must mean 'even split'"

    def test_share_amount_rejects_negatives(self):
        import pydantic

        from app.schemas.split import AssignmentIn

        with pytest.raises(pydantic.ValidationError):
            AssignmentIn(
                itemId="33333333-3333-3333-3333-333333333333",
                assigneeEmail="milo@example.com",
                shareAmount=Decimal("-1"),
            )

    def test_partial_share_is_accepted(self):
        from app.schemas.split import AssignmentIn

        a = AssignmentIn(
            itemId="33333333-3333-3333-3333-333333333333",
            assigneeEmail="milo@example.com",
            shareAmount=Decimal("40.00"),
        )
        assert a.share_amount == Decimal("40.00")

    def test_over_assignment_is_guarded(self):
        """The check must count assignments ALREADY on the item, not just the
        ones in this request — assignments is unique per split, not per item,
        so a second split over the same item would otherwise slip past."""
        import inspect

        from app.repositories import splits as repo

        src = inspect.getsource(repo.create)
        assert "OverAssigned" in src
        assert "response_status <> 'rejectedTwice'" in src, (
            "a terminally-rejected share never transfers, so it must not "
            "consume any of the item's price"
        )

    def test_over_assigned_carries_the_numbers(self):
        from app.repositories.splits import OverAssigned

        exc = OverAssigned("ชาไทย", Decimal("100.00"), Decimal("150.00"))
        assert "100.00" in str(exc) and "150.00" in str(exc)


class TestNobodyShareSerializes:
    """A share with no assignee must survive serialization.

    `AssignmentOut.assignee_user_id` was declared non-nullable. The moment a
    nobody-share existed (0007) the whole split failed to serialize, so the
    summary screen got a 500 instead of a breakdown — and the amount was
    invisible in the UI even though it had already left the payer's total.
    """

    def test_assignee_may_be_null(self):
        row = _row(assignee_user_id=None, assignee_email=None,
                   assignee_name=None, response_status="discarded")
        out = _assignment_out(row, caller="owner-uid", owner="owner-uid")
        assert out.assignee_user_id is None
        assert out.response_status == "discarded"

    def test_item_price_is_carried(self):
        """The client needs the item's full price to show the payer's own
        remainder; without it a ฿20 item split ฿5/฿5 shows ฿10 and the other
        half has no explanation."""
        out = _assignment_out(_row(item_price=Decimal("20.00")),
                              caller="firebase-uid-assignee", owner="owner-uid")
        assert out.item_price == Decimal("20.00")
        assert "itemPrice" in out.model_dump(by_alias=True)

    @pytest.mark.parametrize("func_name", ["get", "get_assignment"])
    def test_queries_left_join_users(self, func_name):
        """An inner join on users drops nobody-shares from their own split."""
        import inspect

        from app.repositories import splits as repo

        sql = inspect.getsource(getattr(repo, func_name))
        assert "left join users u" in sql, (
            f"repo.{func_name}() inner-joins users, which silently discards "
            "any share whose assignee is NULL"
        )

    def test_create_rolls_the_split_status_up(self):
        """A split of only nobody-shares is settled on arrival — nothing is
        pending, and a 'Pending responses' banner would promise an exchange
        that cannot happen."""
        import inspect

        from app.repositories import splits as repo

        assert "split_status_for" in inspect.getsource(repo.create)


class TestShareAmountCanBeChanged:
    """An owner can correct a share and ask again.

    Without this the only way to fix a wrong amount was POST /splits again,
    which creates a SECOND assignment for the same (item, person) pair —
    unique is per split, not per item — and the item gets counted twice.
    """

    def test_route_is_registered(self):
        from app.api.v1.endpoints.splits import router

        paths = {r.path for r in router.routes}
        assert "/splits/{split_id}/assignments/{assignment_id}/amount" in paths

    def test_editing_reopens_the_exchange(self):
        """Declining ฿40 is not declining ฿25. Carrying the old answer over to
        a new number would credit the assignee with a decision they never
        made, so the row goes back to pending and they are notified again."""
        import inspect

        from app.repositories import splits as repo

        src = inspect.getsource(repo.update_share_amount)
        # An assigned row goes back to pending; the CASE is there because an
        # unassigned one must stay 'discarded' (see TestEditingANobodyShare).
        assert "else 'pending'" in src
        assert "responded_at = null" in src
        assert "splitCreated" in src

    def test_accepted_shares_are_refused(self):
        """Their history already contains the amount; rewriting it from the
        payer's side would change someone else's totals without agreement."""
        import inspect

        from app.repositories import splits as repo

        src = inspect.getsource(repo.update_share_amount)
        assert '"accepted"' in src and "InvalidTransition" in src

    def test_the_price_ceiling_still_applies(self):
        import inspect

        from app.repositories import splits as repo

        src = inspect.getsource(repo.update_share_amount)
        assert "OverAssigned" in src
        assert "id <> $2::uuid" in src, (
            "the row being edited must be excluded from the existing total, "
            "or its own old amount is counted against the new one"
        )


class TestEditingANobodyShare:
    """Changing the amount of a nobody-share must not try to make it pending.

    `assignments_nobody_is_discarded` (0007) says an unassigned row may only
    be 'discarded'. Setting 'pending' first and correcting it in a second
    statement violates the check mid-transaction — the edit 500'd rather than
    being refused cleanly.
    """

    def test_status_is_decided_in_one_statement(self):
        import inspect

        from app.repositories import splits as repo

        src = inspect.getsource(repo.update_share_amount)
        assert "when assignee_user_id is null then 'discarded'" in src, (
            "the new status must be chosen inside the UPDATE, not patched up "
            "afterwards, or the check constraint fires first"
        )

    def test_no_notification_without_an_assignee(self):
        import inspect

        from app.repositories import splits as repo

        src = inspect.getsource(repo.update_share_amount)
        assert 'row["assignee_user_id"] is not None' in src
