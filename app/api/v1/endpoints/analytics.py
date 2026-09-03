"""Analytics — donut, trend, drill-down and the home-screen summary.

Backs the Flutter Analytics screen (instructions.md §7.9) and the Home
spending card (§7.3).
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.core.auth import CurrentUser, current_user
from app.repositories import expenses as repo
from app.schemas.expense import (
    CategoryTotal,
    DailyTotal,
    PeriodSummary,
    SubcategoryTotal,
)
from app.services.categorization.pipeline import CATEGORIES

router = APIRouter(prefix="/analytics", tags=["analytics"])

# The Flutter period toggle is This Week / This Month / This Year (§7.9).
PERIODS = {"week", "month", "year"}


def shift_back_one_period(start: date, end: date, period: str | None) -> tuple[date, date]:
    """The comparison window for "vs last month".

    For a NAMED period this is the same span in the previous calendar period,
    not merely the days immediately before. On the 2nd of September,
    "this month" is Sep 1-2, and the honest comparison is Aug 1-2 — the same
    stage of the previous month. Comparing against Aug 30-31 (the preceding
    48 hours) would answer a question nobody asked and would swing wildly
    with whatever happened to be bought two days ago.

    For an explicit date range there is no calendar anchor to reason about,
    so an equal-length window immediately before is the only sensible choice.
    """
    if period == "week":
        return start - timedelta(days=7), end - timedelta(days=7)
    if period == "month":
        return _add_months(start, -1), _add_months(end, -1)
    if period == "year":
        return _same_day_prev_year(start), _same_day_prev_year(end)
    span = end - start
    return start - span - timedelta(days=1), start - timedelta(days=1)


def _add_months(d: date, months: int) -> date:
    """Shift by whole months, clamping to the target month's length so
    31 March - 1 month lands on 28/29 February rather than raising."""
    month_index = d.month - 1 + months
    year = d.year + month_index // 12
    month = month_index % 12 + 1
    day = min(d.day, _days_in_month(year, month))
    return date(year, month, day)


def _days_in_month(year: int, month: int) -> int:
    import calendar
    return calendar.monthrange(year, month)[1]


def _same_day_prev_year(d: date) -> date:
    try:
        return d.replace(year=d.year - 1)
    except ValueError:      # 29 February in a non-leap previous year
        return d.replace(year=d.year - 1, day=28)


def resolve_period(
    period: str | None,
    date_from: date | None,
    date_to: date | None,
    anchor: date | None = None,
) -> tuple[date, date]:
    """Turn a named period into a concrete range.

    Explicit dates win when given. Periods are calendar-anchored — "month"
    means the 1st to the end, not the last 30 days — because that is the
    user's mental model and it is what makes the month-over-month comparison
    meaningful.

    `anchor` is any day inside the period of interest, which is how the client
    steps backwards through history: August is `period=month&anchor=2026-08-01`.
    Without it the period is the CURRENT one, and a current period stops at
    today rather than running to a future month-end — nobody has spending
    recorded for next week.
    """
    if date_from and date_to:
        if date_from > date_to:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="dateFrom must not be after dateTo.",
            )
        return date_from, date_to

    today = date.today()
    at = anchor or today
    period = (period or "month").lower()
    if period not in PERIODS:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Unknown period {period!r}. Expected one of {sorted(PERIODS)}.",
        )

    if period == "week":
        start = at - timedelta(days=at.weekday())        # Monday-anchored
        end = start + timedelta(days=6)
    elif period == "month":
        start = at.replace(day=1)
        end = date(start.year, start.month, _days_in_month(start.year, start.month))
    else:
        start = at.replace(month=1, day=1)
        end = at.replace(month=12, day=31)

    # A period containing today ends today: showing an empty rest-of-month
    # tail flattens the trend chart and makes "this month" look like a drop.
    return start, min(end, today) if start <= today <= end else end


@router.get("/by-category", response_model=list[CategoryTotal])
async def by_category(
    period: str | None = None,
    anchor: date | None = Query(
        None, description="Any day inside the period of interest; omit for the current one."
    ),
    date_from: date | None = Query(None, alias="dateFrom"),
    date_to: date | None = Query(None, alias="dateTo"),
    user: CurrentUser = Depends(current_user),
) -> list[CategoryTotal]:
    """Spending per category — the donut chart.

    Categories with no spending are omitted rather than returned as zero: a
    donut cannot draw a zero slice, and a legend full of empty categories
    buries the ones that matter.
    """
    start, end = resolve_period(period, date_from, date_to, anchor)
    rows = await repo.spending_by_category(user.uid, start, end)
    grand = sum((r["total"] for r in rows), Decimal("0"))
    return [
        CategoryTotal(
            category=r["category"],
            total=r["total"],
            item_count=r["item_count"],
            share=float(r["total"] / grand) if grand else 0.0,
        )
        for r in rows
    ]


@router.get("/by-subcategory", response_model=list[SubcategoryTotal])
async def by_subcategory(
    category: str,
    period: str | None = None,
    anchor: date | None = Query(
        None, description="Any day inside the period of interest; omit for the current one."
    ),
    date_from: date | None = Query(None, alias="dateFrom"),
    date_to: date | None = Query(None, alias="dateTo"),
    user: CurrentUser = Depends(current_user),
) -> list[SubcategoryTotal]:
    """Drill-down when the user taps a donut segment (§7.9)."""
    if category not in CATEGORIES:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Unknown category {category!r}. Expected one of {CATEGORIES}.",
        )
    start, end = resolve_period(period, date_from, date_to, anchor)
    rows = await repo.spending_by_subcategory(user.uid, category, start, end)
    return [
        SubcategoryTotal(
            subcategory=r["subcategory"], total=r["total"], item_count=r["item_count"]
        )
        for r in rows
    ]


@router.get("/trend", response_model=list[DailyTotal])
async def trend(
    period: str | None = None,
    anchor: date | None = Query(
        None, description="Any day inside the period of interest; omit for the current one."
    ),
    date_from: date | None = Query(None, alias="dateFrom"),
    date_to: date | None = Query(None, alias="dateTo"),
    user: CurrentUser = Depends(current_user),
) -> list[DailyTotal]:
    """Daily totals across the period, zero-filled so gaps render as gaps."""
    start, end = resolve_period(period, date_from, date_to, anchor)
    if (end - start).days > 366:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Trend range is limited to 366 days.",
        )
    rows = await repo.spending_trend(user.uid, start, end)
    return [DailyTotal(day=r["day"], total=r["total"]) for r in rows]


@router.get("/summary", response_model=PeriodSummary)
async def summary(
    period: str | None = None,
    anchor: date | None = Query(
        None, description="Any day inside the period of interest; omit for the current one."
    ),
    date_from: date | None = Query(None, alias="dateFrom"),
    date_to: date | None = Query(None, alias="dateTo"),
    user: CurrentUser = Depends(current_user),
) -> PeriodSummary:
    """Period total plus the comparison the home card shows
    ("฿12,480 this month · 8% less than last month")."""
    start, end = resolve_period(period, date_from, date_to, anchor)
    prev_start, prev_end = shift_back_one_period(
        start, end, (period or "month").lower() if not (date_from and date_to) else None
    )
    # Comparing a PAST period must use that period's full span, not a span
    # truncated at today — otherwise August (31 days) is compared against a
    # part-month and always looks like a jump.
    row = await repo.period_summary(user.uid, start, end, prev_start, prev_end)

    current = row["current_total"] or Decimal("0")
    previous = row["previous_total"] or Decimal("0")
    # Null rather than a fabricated percentage when there is nothing to
    # compare against — see the field's docstring.
    change = float((current - previous) / previous * 100) if previous > 0 else None

    return PeriodSummary(
        date_from=start,
        date_to=end,
        previous_from=prev_start,
        previous_to=prev_end,
        total=current,
        item_count=row["current_count"] or 0,
        previous_total=previous,
        change_pct=change,
    )
