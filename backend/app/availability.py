"""Pure time arithmetic: opening hours, blackouts, buffers and free slots.

All intervals are half-open ``(start, end)`` pairs of UTC datetimes.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Iterable, Sequence
from zoneinfo import ZoneInfo

Interval = tuple[datetime, datetime]
UTC = timezone.utc


@dataclass(frozen=True)
class WeeklyRule:
    weekday: int  # 0 = Monday
    open_minute: int
    close_minute: int  # may exceed 1440 to run past midnight


@dataclass(frozen=True)
class Slot:
    start: datetime
    end: datetime
    units_free: int


def resolve_local(local: datetime, tz: ZoneInfo, *, closing: bool) -> datetime:
    """Convert a naive wall-clock time to UTC, coping with DST.

    Repeated times (clocks go back): open at the first occurrence, close at the
    second. Skipped times (clocks go forward): shift forward by the gap.
    """
    first = local.replace(tzinfo=tz, fold=0).astimezone(UTC)
    second = local.replace(tzinfo=tz, fold=1).astimezone(UTC)
    if first < second:  # ambiguous
        return second if closing else first
    return first  # normal, or skipped


def merge(intervals: Iterable[Interval]) -> list[Interval]:
    """Union of intervals; touching intervals are joined."""
    merged: list[Interval] = []
    for start, end in sorted(intervals):
        if end <= start:
            continue
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def overlaps(a: Interval, b: Interval) -> bool:
    return a[0] < b[1] and b[0] < a[1]


def open_windows(rules: Sequence[WeeklyRule], tz_name: str, start: datetime, end: datetime) -> list[Interval]:
    """Merged opening windows that touch [start, end). Windows are not clipped."""
    tz = ZoneInfo(tz_name)
    day: date = start.astimezone(tz).date() - timedelta(days=2)
    last: date = end.astimezone(tz).date() + timedelta(days=2)
    windows = []
    while day <= last:
        midnight = datetime.combine(day, time())
        for rule in rules:
            if rule.weekday == day.weekday():
                opens = resolve_local(midnight + timedelta(minutes=rule.open_minute), tz, closing=False)
                closes = resolve_local(midnight + timedelta(minutes=rule.close_minute), tz, closing=True)
                windows.append((opens, closes))
        day += timedelta(days=1)
    return [w for w in merge(windows) if overlaps(w, (start, end))]


def blocked_range(start: datetime, end: datetime, before_min: int, after_min: int) -> Interval:
    """The time a booking really occupies, including setup and cleanup buffers."""
    return start - timedelta(minutes=before_min), end + timedelta(minutes=after_min)


def is_bookable(during: Interval, blocked: Interval, windows: Sequence[Interval],
                blackouts: Sequence[Interval]) -> bool:
    """The booking sits inside opening hours and, buffers included, avoids blackouts.

    Buffers may extend outside opening hours (staff can set up before opening).
    """
    inside = any(w[0] <= during[0] and during[1] <= w[1] for w in windows)
    return inside and not any(overlaps(blocked, b) for b in blackouts)


def free_units(blocked: Interval, capacity: int, busy: Iterable[tuple[int, Interval]]) -> list[int]:
    """Units (1..capacity) free for the whole blocked range."""
    taken = {unit for unit, interval in busy if overlaps(blocked, interval)}
    return [u for u in range(1, capacity + 1) if u not in taken]


def free_slots(*, rules: Sequence[WeeklyRule], tz_name: str, start: datetime, end: datetime,
               duration_min: int, step_min: int, capacity: int,
               buffer_before_min: int, buffer_after_min: int,
               blackouts: Sequence[Interval], busy: Sequence[tuple[int, Interval]],
               now: datetime) -> list[Slot]:
    """Bookable slots of ``duration_min`` whose start lies in [start, end).

    Candidate starts step from the beginning of each opening window.
    """
    duration = timedelta(minutes=duration_min)
    step = timedelta(minutes=step_min)
    windows = open_windows(rules, tz_name, start, end)
    slots = []
    for window in windows:
        candidate = window[0]
        while candidate < end and candidate + duration <= window[1]:
            if candidate >= start and candidate > now:
                during = (candidate, candidate + duration)
                blocked = blocked_range(*during, buffer_before_min, buffer_after_min)
                if is_bookable(during, blocked, [window], blackouts):
                    units = free_units(blocked, capacity, busy)
                    if units:
                        slots.append(Slot(during[0], during[1], len(units)))
            candidate += step
    return slots
