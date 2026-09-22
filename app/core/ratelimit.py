"""Per-user rate limiting for the few endpoints worth abusing.

A Firebase token is free to mint per account, so "authenticated" is not
"trusted". Most routes are cheap reads scoped to the caller and need no
limit; three are not:

  categorize      several DB queries per item, a transaction per receipt,
                  and — via the learning loop — writes to the shared catalog
  extract         forwards photos to a single GPU with a queue of 8
  users/search    the only endpoint that answers questions about OTHER
                  accounts (exact email match, but still a yes/no oracle)

Token bucket, in memory, keyed by uid. In-memory is deliberate: the backend
is one process, and a limit that survives restarts or spans replicas is not
a problem this deployment has. Nothing here is a substitute for network-
level protection of the engine tunnel.
"""

from __future__ import annotations

import time
from collections import defaultdict
from dataclasses import dataclass, field

from fastapi import Depends, HTTPException, status

from app.core.auth import CurrentUser, current_user


@dataclass
class _Bucket:
    tokens: float
    updated: float


@dataclass
class RateLimit:
    """`burst` requests at once, refilling at `per_minute` steady state."""

    per_minute: float
    burst: int
    _buckets: dict[str, _Bucket] = field(default_factory=dict)

    def allow(self, key: str, now: float | None = None) -> tuple[bool, float]:
        """Return (allowed, seconds until the next token) for `key`."""
        now = time.monotonic() if now is None else now
        bucket = self._buckets.get(key)
        if bucket is None:
            bucket = self._buckets[key] = _Bucket(tokens=float(self.burst), updated=now)
        rate = self.per_minute / 60.0
        bucket.tokens = min(float(self.burst), bucket.tokens + (now - bucket.updated) * rate)
        bucket.updated = now
        if bucket.tokens >= 1.0:
            bucket.tokens -= 1.0
            return True, 0.0
        return False, (1.0 - bucket.tokens) / rate

    def reset(self) -> None:
        self._buckets.clear()

    def dependency(self):
        """A FastAPI dependency that applies this limit to the current user."""

        async def _limited(user: CurrentUser = Depends(current_user)) -> CurrentUser:
            allowed, wait = self.allow(user.uid)
            if not allowed:
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail="Too many requests — try again shortly.",
                    headers={"Retry-After": str(max(1, int(wait + 0.999)))},
                )
            return user

        return _limited


# A person confirms a receipt every minute or two at the very most; 30/min
# with a burst of 10 is invisible to them and a wall to a script.
categorize_limit = RateLimit(per_minute=30, burst=10)

# One GPU, queue of 8 (engine/config.py). Each extract is 3-6 s of it.
extract_limit = RateLimit(per_minute=10, burst=5)

# Typing an email and pressing "add" happens a few times a session.
search_limit = RateLimit(per_minute=20, burst=10)

_all = (categorize_limit, extract_limit, search_limit)


def reset_all() -> None:
    """Tests share a process; give each one a clean slate."""
    for limit in _all:
        limit.reset()
