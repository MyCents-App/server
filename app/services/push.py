"""FCM push for stored notifications.

The notifications table stays the source of truth; push is a best-effort
copy sent to the phone's tray. So it runs AFTER the transaction that wrote
the notification has committed, in the background, and a failure here is
logged and dropped — it can never fail or slow the request that caused it,
and the bell in the app still shows the notification either way.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable

from fastapi.concurrency import run_in_threadpool
from firebase_admin import messaging

from app.core import auth
from app.db import session

logger = logging.getLogger(__name__)

# create_task only keeps a weak reference; without this a send can be
# garbage-collected half way through.
_in_flight: set[asyncio.Task] = set()

_ROWS = """
select n.id, n.user_id, n.type::text as type, n.merchant_name,
       n.item_summary, n.related_assignment_id, u.display_name as actor_name
  from notifications n
  left join users u on u.id = n.actor_user_id
 where n.id = any($1::uuid[]);
"""


def _text(type_: str, who: str | None, shop: str | None,
          items: str | None = None) -> tuple[str, str]:
    """(title, body) for the tray.

    Mirrors notificationText in the app's mappers.dart. The in-app list
    composes its own wording from the stored facts; this copy exists only
    because a tray notification has to be rendered while the app is closed,
    so change both together.
    """
    who = who or "Someone"
    at = f" from {shop}" if shop else ""
    # A manual expense files its own name as the merchant: no "Dinner from
    # Dinner".
    where = "" if items and items == shop else at
    body = {
        "splitCreated": f"{who} shared {items or 'an item'} with you{where}.",
        "splitAccepted": f"{who} accepted the item you shared{at}.",
        "splitRejected": f"{who} didn't accept the item you shared{at}.",
        "splitRejectedOnce": f"{who} didn't accept the item you shared{at}.",
        "splitInsisted": f"{who} thinks this is correct — please take another look.",
        "splitUnresolved": f"{who} declined again{at}. This item stays with you.",
        "splitSettled": f"Everyone has responded to your split{at}.",
        "friendRequest": f"{who} added you as a friend.",
    }.get(type_, "You have a new notification.")
    return "MyCents", body


def dispatch(notification_ids: Iterable[str]) -> None:
    """Push these notifications in the background. Call after commit."""
    ids = [str(i) for i in notification_ids]
    if not ids or auth._app is None:
        # No Admin SDK under AUTH_DEV_BYPASS, so nothing to send with.
        return
    task = asyncio.create_task(_send(ids))
    _in_flight.add(task)
    task.add_done_callback(_in_flight.discard)


async def _send(ids: list[str]) -> None:
    try:
        rows = await session.fetch_all(_ROWS, ids)
        for row in rows:
            tokens = [
                r["token"]
                for r in await session.fetch_all(
                    "select token from device_tokens where user_id = $1;",
                    row["user_id"],
                )
            ]
            if not tokens:
                # Said out loud: a phone that never registered (notifications
                # refused at the prompt, most often) used to look exactly
                # like a push that went out fine (14 Nov 2026).
                logger.info("push skipped: %s for %s has no registered device",
                            row["type"], row["user_id"])
                continue
            title, body = _text(row["type"], row["actor_name"],
                                row["merchant_name"], row["item_summary"])
            message = messaging.MulticastMessage(
                tokens=tokens,
                notification=messaging.Notification(title=title, body=body),
                # Strings only — FCM data values must be. The app reads these
                # to open the right screen when the notification is tapped.
                data={
                    "notificationId": str(row["id"]),
                    "type": row["type"],
                    "assignmentId": str(row["related_assignment_id"] or ""),
                },
                android=messaging.AndroidConfig(
                    priority="high",
                    notification=messaging.AndroidNotification(
                        channel_id="mycents_default",
                    ),
                ),
            )
            response = await run_in_threadpool(
                messaging.send_each_for_multicast, message
            )
            logger.info("push sent: %s for %s to %d device(s), %d failed",
                        row["type"], row["user_id"], len(tokens),
                        response.failure_count)
            await _prune(tokens, response)
    except Exception:
        logger.exception("push dispatch failed for %s", ids)


async def _prune(tokens: list[str], response: messaging.BatchResponse) -> None:
    """Drop tokens FCM says are dead (app uninstalled, data cleared)."""
    dead = [
        token
        for token, result in zip(tokens, response.responses)
        if not result.success
        and isinstance(result.exception, messaging.UnregisteredError)
    ]
    for result in response.responses:
        if not result.success and not isinstance(
            result.exception, messaging.UnregisteredError
        ):
            logger.warning("push send failed: %s", result.exception)
    if dead:
        await session.fetch_value(
            "with d as (delete from device_tokens where token = any($1::text[]) "
            "returning 1) select count(*) from d;",
            dead,
        )
        logger.info("pruned %d dead device token(s)", len(dead))
