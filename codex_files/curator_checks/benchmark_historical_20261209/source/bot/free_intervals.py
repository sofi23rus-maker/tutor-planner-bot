"""Find maximal free intervals by sorting and merging occupied intervals."""
from dataclasses import dataclass
from datetime import datetime, timedelta


@dataclass(frozen=True)
class FreeInterval:
    start: datetime
    end: datetime
    latest_start: datetime


def find_free_intervals(lessons, window_start, window_end, duration, now):
    """Return gaps long enough for duration, with future, minute-aligned starts.

    Intervals are half-open: a lesson may start when another ends. The caller
    supplies only the current owner's lessons. Previous-day lessons are included
    so their portions after midnight also block time. No records are changed.
    Complexity: O(n log n) time and O(n) additional memory.
    """
    if type(duration) is not int or not 1 <= duration <= 1440:
        raise ValueError('Duration must be between 1 and 1440 minutes')
    if any(not isinstance(value, datetime) or value.tzinfo is not None
           for value in (window_start, window_end, now)):
        raise ValueError('Naive local datetimes are required')
    if not timedelta(0) < window_end - window_start <= timedelta(days=1):
        raise ValueError('The search window must be positive and at most one day')
    if any(value.second or value.microsecond for value in (window_start, window_end)):
        raise ValueError('Search boundaries must have minute precision')
    required = timedelta(minutes=duration)
    first_future_minute = now.replace(second=0, microsecond=0) + timedelta(minutes=1)
    start = max(window_start, first_future_minute)
    if window_end - start < required:
        return []

    occupied = []
    for lesson in lessons:
        begin = datetime.fromisoformat(f"{lesson['date']}T{lesson['time']}")
        finish = begin + timedelta(minutes=lesson['duration'])
        if begin < window_end and finish > start:
            occupied.append((max(begin, start), min(finish, window_end)))
    occupied.sort()
    merged = []
    for begin, finish in occupied:
        if merged and begin <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(finish, merged[-1][1]))
        else:
            merged.append((begin, finish))

    result = []
    cursor = start
    for begin, finish in merged:
        if begin - cursor >= required:
            result.append(FreeInterval(cursor, begin, begin - required))
        cursor = finish
    if window_end - cursor >= required:
        result.append(FreeInterval(cursor, window_end, window_end - required))
    return result
