"""Readable week times, such as "Mon-Fri 06:30-08:00", for AI assistants (see llm.py).

A time is a set of days and a start and end on a 24-hour clock. An end at or before the
start is on the next day, so "Fri 22:00-06:00" runs overnight and "Mon 06:00-06:00" runs
24 hours. "24:00" is midnight at the end of the day.

Days are names or their abbreviations ("Mon", "monday", "Tu"), ranges ("Mon-Fri",
"Fri-Mon" wraps around the week), lists ("Mon,Wed,Fri") and the words "daily",
"weekdays" and "weekends". Times may also be written "6:30", "6:30am" or "6pm".
"""

import re
from collections.abc import Iterable, Sequence

from .model import DAYS_PER_WEEK, MINUTES_PER_DAY, ConfigError

DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_FULL_DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_WORDS: dict[str, tuple[int, ...]] = {
    "daily": tuple(range(DAYS_PER_WEEK)),
    "every day": tuple(range(DAYS_PER_WEEK)),
    "everyday": tuple(range(DAYS_PER_WEEK)),
    "weekdays": (0, 1, 2, 3, 4),
    "weekends": (5, 6),
    "weekend": (5, 6),
}

type When = tuple[int, int, int]
"""(day, start, duration): a block's day (Monday = 0), start minute and length in minutes."""

_CLOCK = r"\d{1,2}(?::\d{2})?(?:\s*[ap]\.?m\.?)?"
_TIME_RE = re.compile(
    rf"^\s*(?P<days>.*?)\s*(?P<start>{_CLOCK})\s*(?:-|\u2013|\u2014|\bto\b)\s*(?P<end>{_CLOCK})\s*$",
    re.IGNORECASE,
)
_CLOCK_RE = re.compile(r"^(?P<h>\d{1,2})(?::(?P<m>\d{2}))?\s*(?:(?P<ampm>[ap])\.?m\.?)?$", re.I)
_RANGE_RE = re.compile(r"\s*(?:-|\u2013|\u2014|\bto\b)\s*", re.IGNORECASE)

FORMAT_HELP = (
    'a time is days, then a start and end on a 24-hour clock, such as "Mon-Fri 06:30-08:00"'
)


def clock(minute: int) -> str:
    """A minute of the day (0-1440) as "06:30"; 1440 is "24:00"."""
    return f"{minute // 60:02d}:{minute % 60:02d}"


def format_when(day: int, start: int, duration: int) -> str:
    """One block's time, such as "Mon 06:30-08:00" or "Fri 22:00-06:00"."""
    return f"{DAYS[day]} {clock(start)}-{clock(_end(start, duration))}"


def _end(start: int, duration: int) -> int:
    """The end on the clock: "24:00" when it ends at midnight, the next day's time if later."""
    end = start + duration
    return end if end == MINUTES_PER_DAY else end % MINUTES_PER_DAY


def format_days(days: Iterable[int]) -> str:
    """Days as ranges and lists in week order, such as "Mon-Wed,Fri"."""
    ordered = sorted(set(days))
    parts: list[str] = []
    i = 0
    while i < len(ordered):
        j = i
        while j + 1 < len(ordered) and ordered[j + 1] == ordered[j] + 1:
            j += 1
        first, last = DAYS[ordered[i]], DAYS[ordered[j]]
        parts.append(first if i == j else f"{first}-{last}")
        i = j + 1
    return ",".join(parts)


def format_times(whens: Iterable[When]) -> list[str]:
    """Times as few strings as possible: the days that share a start and end are combined.

    The result is in week order (by its first day, then its start).
    """
    by_window: dict[tuple[int, int], list[int]] = {}
    for day, start, duration in whens:
        by_window.setdefault((start, duration), []).append(day)
    entries: list[tuple[int, str]] = []
    for (start, duration), days in by_window.items():
        remaining = sorted(days)
        while remaining:
            # A day listed twice (two blocks at the same time) goes into another entry.
            layer = sorted(set(remaining))
            for day in layer:
                remaining.remove(day)
            text = f"{format_days(layer)} {clock(start)}-{clock(_end(start, duration))}"
            entries.append((layer[0] * MINUTES_PER_DAY + start, text))
    return [text for _, text in sorted(entries, key=lambda e: e[0])]


def _parse_clock(text: str, *, end: bool) -> int:
    match = _CLOCK_RE.match(text.strip())
    if match is None:
        raise ValueError(f'"{text}" isn\'t a time of day')
    hours, minutes = int(match["h"]), int(match["m"] or 0)
    if minutes > 59:
        raise ValueError(f'"{text}" has more than 59 minutes')
    if match["ampm"]:
        if not 1 <= hours <= 12:
            raise ValueError(f'"{text}" needs an hour from 1 to 12')
        hours = hours % 12 + (12 if match["ampm"].lower() == "p" else 0)
    elif hours == 24 and minutes == 0 and end:
        return MINUTES_PER_DAY
    elif hours > 23:
        raise ValueError(f'"{text}" needs an hour from 0 to 23' + (" (or 24:00)" if end else ""))
    return hours * 60 + minutes


def _parse_day(text: str) -> int:
    word = text.strip().rstrip(".").lower()
    matches = [i for i, name in enumerate(_FULL_DAYS) if len(word) >= 2 and name.startswith(word)]
    if len(matches) != 1:
        raise ValueError(f'"{text.strip()}" isn\'t a day')
    return matches[0]


def parse_days(text: str) -> list[int]:
    """The days of a day list, in the order written, without repeats."""
    days: list[int] = []
    for raw in re.split(r"\s*(?:,|&|\band\b)\s*", text.strip(), flags=re.IGNORECASE):
        item = raw.strip()
        if not item:
            raise ValueError("a day is missing")
        word = item.lower()
        if word in _WORDS:
            days.extend(_WORDS[word])
            continue
        ends = _RANGE_RE.split(item)
        if len(ends) == 1:
            days.append(_parse_day(item))
        elif len(ends) == 2:
            first, last = _parse_day(ends[0]), _parse_day(ends[1])
            days.extend((first + i) % DAYS_PER_WEEK for i in range((last - first) % 7 + 1))
        else:
            raise ValueError(f'"{item}" isn\'t a day or a range of days')
    return list(dict.fromkeys(days))


def parse_time(text: str) -> list[When]:
    """One time, such as "Mon-Fri 06:30-08:00", as one (day, start, duration) per day."""
    match = _TIME_RE.match(text)
    if match is None or not match["days"].strip():
        raise ValueError(FORMAT_HELP)
    days = parse_days(match["days"])
    start = _parse_clock(match["start"], end=False)
    end = _parse_clock(match["end"], end=True)
    duration = (end - start) % MINUTES_PER_DAY or MINUTES_PER_DAY
    if end == MINUTES_PER_DAY:
        duration = MINUTES_PER_DAY - start
    return [(day, start, duration) for day in days]


def parse_times(texts: Sequence[str], path: str) -> list[When]:
    """Several times, as one (day, start, duration) per block. Errors name ``path[i]``."""
    whens: list[When] = []
    for i, text in enumerate(texts):
        if not isinstance(text, str):
            raise ConfigError(f"{path}[{i}]", "must be a string, " + FORMAT_HELP)
        try:
            whens.extend(parse_time(text))
        except ValueError as err:
            raise ConfigError(f"{path}[{i}]", f'"{text}": {err}') from err
    return whens
