"""Push copy and the no-SDK guard (app/services/push.py)."""

from __future__ import annotations

import asyncio

from app.services import push


def test_text_names_the_actor_and_shop():
    title, body = push._text("splitCreated", "Alice", "Makro")
    assert title == "MyCents"
    assert body == "Alice shared an item with you from Makro."
    assert push._text("splitCreated", "Alice", "Makro", "Coke and Chips")[1] == (
        "Alice shared Coke and Chips with you from Makro.")
    # A manual expense's merchant is its own name.
    assert push._text("splitCreated", "Alice", "Dinner", "Dinner")[1] == (
        "Alice shared Dinner with you.")


def test_text_falls_back_when_facts_are_missing():
    assert push._text("splitAccepted", None, None)[1] == (
        "Someone accepted the item you shared."
    )
    assert push._text("notARealType", "Bob", None)[1] == (
        "You have a new notification."
    )


def test_dispatch_is_a_noop_without_the_admin_sdk(monkeypatch):
    # Under AUTH_DEV_BYPASS there is no Firebase app to send with; dispatch
    # must return quietly rather than schedule a send that will throw.
    monkeypatch.setattr(push.auth, "_app", None)

    async def run():
        push.dispatch(["00000000-0000-0000-0000-000000000000"])
        assert not push._in_flight

    asyncio.run(run())


def test_item_summary_names_every_item_up_to_three():
    from app.repositories.splits import _item_summary
    assert _item_summary(["Coke"]) == "Coke"
    assert _item_summary(["Coke", "Chips"]) == "Coke and Chips"
    assert _item_summary(["Coke", "Chips", "Ice"]) == "Coke, Chips and Ice"
    assert _item_summary(["A", "B", "C", "D", "E"]) == "A, B, C and 2 more"
