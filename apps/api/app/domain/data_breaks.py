"""A change in the customer's data must not read as a change in their business (ADR 0042). Pure.

When a recording rule changes (rows no longer written for empty stock, a new source), every item
moves at once and a "usual level" computed across that date is meaningless. Such a date is a
break. Detection only compares weeks after it.

Two sources: the breaks Discovery measured in the history, and a jump of many times in the typical
item of a metric that holds the following week.
"""

from collections.abc import Iterable, Mapping, Sequence
from datetime import date, timedelta
from statistics import median
from typing import Any

from app.domain.discovery_cards import area_of
from app.domain.onboarding_context import SHAPE_AREA


def declared(time_profile: Mapping[str, Any] | None) -> dict[str, list[date]]:
    """Data shape -> the dates Discovery saw the rows recorded per day jump, for the shapes of the
    area whose table was profiled."""
    if not time_profile:
        return {}
    area = area_of(str(time_profile.get("table") or ""))
    days = []
    for b in time_profile.get("row_breaks") or []:
        try:
            days.append(date.fromisoformat(str(b["to"])[:10]))
        except (KeyError, ValueError):
            continue
    if not days:
        return {}
    return {shape: days for shape, a in SHAPE_AREA.items() if a == area}


def network_breaks(
    series: Mapping[str, Sequence[tuple[date, float]]], jump: float, min_items: int
) -> list[date]:
    """Weeks where the typical item of one metric moved `jump` times or more and stayed there."""
    by_week: dict[date, list[float]] = {}
    for points in series.values():
        for day, value in points:
            by_week.setdefault(day, []).append(value)
    weeks = sorted(w for w, v in by_week.items() if len(v) >= min_items)
    typical = {w: median(by_week[w]) for w in weeks}
    found = []
    for i in range(1, len(weeks) - 1):
        before, now, after = typical[weeks[i - 1]], typical[weeks[i]], typical[weeks[i + 1]]
        # A typical value below one unit swings by ratios without meaning anything.
        if before <= 0 or now < 0 or max(before, now) < 1:
            continue
        up = now / before >= jump and after / before >= jump**0.5
        down = now / before <= 1 / jump and after / before <= 1 / jump**0.5
        # The fall back after a one-week spike is no change: the week must differ from the one
        # two before it as well.
        earlier = typical[weeks[i - 2]] if i >= 2 else before
        new_level = earlier > 0 and (
            (up and now / earlier >= jump**0.5) or (down and now / earlier <= 1 / jump**0.5)
        )
        if new_level:
            found.append(weeks[i])
    return found


def level_unchanged(
    series: Mapping[str, Sequence[tuple[date, float]]],
    day: date,
    weeks: int,
    tolerance_pct: float,
    min_items: int,
) -> float | None:
    """The typical item's level just after a recorded change over its level just before, when that
    ratio is within `tolerance_pct` of 1: the change altered how rows are kept (a cadence, empty
    rows dropped), not the numbers, so the weeks before it still make a fair usual level. None when
    the level moved, or when too few items have weeks on both sides to tell."""
    if tolerance_pct <= 0 or weeks <= 0:
        return None
    start = day + timedelta(days=(7 - day.weekday()) % 7)  # the first whole week after it
    ratios = []
    for points in series.values():
        before = sorted((d, v) for d, v in points if d + timedelta(days=7) <= day)[-weeks:]
        after = sorted((d, v) for d, v in points if d >= start)[:weeks]
        if len(before) < weeks or len(after) < weeks:
            continue
        level = sum(v for _d, v in before) / weeks
        if level > 0:
            ratios.append(sum(v for _d, v in after) / weeks / level)
    if len(ratios) < min_items:
        return None
    typical = median(ratios)
    band = 1 + tolerance_pct / 100
    return typical if 1 / band <= typical <= band else None


def first_clean_week(breaks: Iterable[date], latest: date) -> date | None:
    """The first week wholly after the newest break that is not in the future of the data. Weekly
    points start on Monday, so a mid-week break spoils its own week."""
    past = [b for b in breaks if b <= latest]
    if not past:
        return None
    day = max(past)
    return day + timedelta(days=(7 - day.weekday()) % 7)
