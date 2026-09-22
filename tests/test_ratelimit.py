"""The token bucket behind the per-user limits: burst, refill, isolation."""

from __future__ import annotations

from app.core.ratelimit import RateLimit


def test_burst_then_refusal():
    rl = RateLimit(per_minute=60, burst=3)
    assert [rl.allow("u", now=0.0)[0] for _ in range(3)] == [True, True, True]
    allowed, wait = rl.allow("u", now=0.0)
    assert not allowed
    assert 0 < wait <= 1.0  # 60/min = one token per second


def test_refills_over_time():
    rl = RateLimit(per_minute=60, burst=1)
    assert rl.allow("u", now=0.0)[0]
    assert not rl.allow("u", now=0.5)[0]
    assert rl.allow("u", now=1.0)[0]


def test_never_exceeds_burst_after_idle():
    rl = RateLimit(per_minute=60, burst=2)
    rl.allow("u", now=0.0)
    results = [rl.allow("u", now=1000.0)[0] for _ in range(3)]
    assert results == [True, True, False]


def test_users_are_independent():
    rl = RateLimit(per_minute=60, burst=1)
    assert rl.allow("a", now=0.0)[0]
    assert rl.allow("b", now=0.0)[0]
    assert not rl.allow("a", now=0.0)[0]
