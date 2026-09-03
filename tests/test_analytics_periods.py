"""Period resolution and the "vs last month" comparison window.

Pure date arithmetic, no database. Worth testing properly because these two
functions decide the single most prominent number in the app — the
percentage on the home screen — and because month arithmetic has sharp edges
(31st, leap days) that only bite on specific calendar days.
"""

from __future__ import annotations

from datetime import date

import pytest
from fastapi import HTTPException

from app.api.v1.endpoints.analytics import (
    _add_months,
    _same_day_prev_year,
    resolve_period,
    shift_back_one_period,
)


class TestResolvePeriod:
    def test_explicit_range_wins(self):
        a, b = date(2026, 1, 1), date(2026, 3, 31)
        assert resolve_period("month", a, b) == (a, b)

    def test_month_is_calendar_anchored(self):
        start, end = resolve_period("month", None, None)
        assert start.day == 1
        assert start.month == end.month == date.today().month

    def test_week_starts_monday(self):
        start, _ = resolve_period("week", None, None)
        assert start.weekday() == 0

    def test_year_starts_january_first(self):
        start, _ = resolve_period("year", None, None)
        assert (start.month, start.day) == (1, 1)

    def test_unknown_period_rejected(self):
        with pytest.raises(HTTPException) as exc:
            resolve_period("fortnight", None, None)
        assert exc.value.status_code == 422

    def test_reversed_range_rejected(self):
        with pytest.raises(HTTPException) as exc:
            resolve_period(None, date(2026, 5, 1), date(2026, 4, 1))
        assert exc.value.status_code == 422


class TestComparisonWindow:
    """The bug this guards: comparing month-to-date against the few days
    immediately before, rather than the same days of the previous month."""

    def test_month_shifts_a_whole_month_back(self):
        prev = shift_back_one_period(date(2026, 9, 1), date(2026, 9, 2), "month")
        assert prev == (date(2026, 8, 1), date(2026, 8, 2))

    def test_month_does_not_return_the_preceding_days(self):
        prev = shift_back_one_period(date(2026, 9, 1), date(2026, 9, 2), "month")
        assert prev != (date(2026, 8, 30), date(2026, 8, 31))

    def test_week_shifts_seven_days(self):
        prev = shift_back_one_period(date(2026, 9, 7), date(2026, 9, 9), "week")
        assert prev == (date(2026, 8, 31), date(2026, 9, 2))

    def test_year_shifts_to_previous_year(self):
        prev = shift_back_one_period(date(2026, 3, 1), date(2026, 3, 5), "year")
        assert prev == (date(2025, 3, 1), date(2025, 3, 5))

    def test_explicit_range_uses_equal_length_preceding_window(self):
        # No calendar anchor to reason about, so the only sensible choice.
        prev = shift_back_one_period(date(2026, 5, 10), date(2026, 5, 19), None)
        assert prev == (date(2026, 4, 30), date(2026, 5, 9))
        assert (prev[1] - prev[0]).days == (date(2026, 5, 19) - date(2026, 5, 10)).days


class TestMonthArithmeticEdges:
    def test_january_rolls_back_to_previous_december(self):
        assert _add_months(date(2026, 1, 15), -1) == date(2025, 12, 15)

    def test_march_31_clamps_to_end_of_february(self):
        # Naively replacing the month raises ValueError on 31 February.
        assert _add_months(date(2026, 3, 31), -1) == date(2026, 2, 28)

    def test_march_31_clamps_to_leap_february(self):
        assert _add_months(date(2028, 3, 31), -1) == date(2028, 2, 29)

    def test_may_31_clamps_to_april_30(self):
        assert _add_months(date(2026, 5, 31), -1) == date(2026, 4, 30)

    def test_leap_day_falls_back_to_28th(self):
        assert _same_day_prev_year(date(2028, 2, 29)) == date(2027, 2, 28)

    def test_ordinary_day_keeps_its_date(self):
        assert _same_day_prev_year(date(2026, 7, 4)) == date(2025, 7, 4)
