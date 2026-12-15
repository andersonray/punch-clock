"""Readable week times: parsing what an AI assistant writes and formatting what it reads."""

import re

import pytest

from logic.model import ConfigError
from logic.weektimes import (
    format_days,
    format_times,
    format_when,
    parse_days,
    parse_time,
    parse_times,
)

MON, TUE, WED, THU, FRI, SAT, SUN = range(7)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Mon 06:30-08:00", [(MON, 390, 90)]),
        ("Mon-Fri 06:30-08:00", [(d, 390, 90) for d in range(5)]),
        ("Mon,Wed,Fri 6:30-8", [(d, 390, 90) for d in (MON, WED, FRI)]),
        ("Fri-Mon 10:00-11:00", [(d, 600, 60) for d in (FRI, SAT, SUN, MON)]),
        ("weekends 08:00 to 10:00", [(SAT, 480, 120), (SUN, 480, 120)]),
        ("daily 07:00-07:30", [(d, 420, 30) for d in range(7)]),
        ("Tuesday and Thurs 6pm-9:30 PM", [(TUE, 1080, 210), (THU, 1080, 210)]),
        ("Sat 12am-12pm", [(SAT, 0, 720)]),
        ("Fri 22:00-06:00", [(FRI, 1320, 480)]),
        ("Sun 22:00-24:00", [(SUN, 1320, 120)]),
        ("Sun 22:00-00:00", [(SUN, 1320, 120)]),
        ("Mon 00:00-24:00", [(MON, 0, 1440)]),
        ("Mon 06:00-06:00", [(MON, 360, 1440)]),
        ("Mon \u2013 Wed 06:00 \u2013 07:00", [(d, 360, 60) for d in (MON, TUE, WED)]),
        ("mon-fri, sun 06:00-07:00", [*((d, 360, 60) for d in range(5)), (SUN, 360, 60)]),
    ],
)
def test_parse_time(text: str, expected: list[tuple[int, int, int]]) -> None:
    assert parse_time(text) == expected


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("06:30-08:00", "a time is days, then a start and end"),
        ("Mon", "a time is days, then a start and end"),
        ("Mon 25:00-26:00", "needs an hour from 0 to 23"),
        ("Mon 06:60-07:00", "has more than 59 minutes"),
        ("Mon 13pm-2pm", "needs an hour from 1 to 12"),
        ("Mon 24:00-02:00", "needs an hour from 0 to 23"),
        ("Funday 06:00-07:00", "isn't a day"),
        ("T 06:00-07:00", "isn't a day"),
        ("Mon-Tue-Wed 06:00-07:00", "isn't a day or a range of days"),
        ("Mon,,Tue 06:00-07:00", "a day is missing"),
    ],
)
def test_parse_time_rejects(text: str, message: str) -> None:
    with pytest.raises(ValueError, match=re.escape(message)):
        parse_time(text)


def test_parse_days_keeps_order_without_repeats() -> None:
    assert parse_days("Wed, Mon-Wed") == [WED, MON, TUE]


def test_parse_times_names_the_bad_time() -> None:
    with pytest.raises(ConfigError) as err:
        parse_times(["Mon 06:00-07:00", "Mon 6:00-"], "changes[0].times")
    assert err.value.path == "changes[0].times[1]"
    assert '"Mon 6:00-"' in err.value.message


@pytest.mark.parametrize(
    ("block", "text"),
    [
        ((MON, 390, 90), "Mon 06:30-08:00"),
        ((FRI, 1320, 480), "Fri 22:00-06:00"),
        ((SUN, 1320, 120), "Sun 22:00-24:00"),
        ((MON, 0, 1440), "Mon 00:00-24:00"),
        ((MON, 360, 1440), "Mon 06:00-06:00"),
    ],
)
def test_format_when(block: tuple[int, int, int], text: str) -> None:
    assert format_when(*block) == text
    assert parse_time(text) == [block]


def test_format_days() -> None:
    assert format_days([FRI, MON, TUE, WED]) == "Mon-Wed,Fri"
    assert format_days([SAT, SUN]) == "Sat-Sun"
    assert format_days(range(7)) == "Mon-Sun"
    assert format_days([MON, WED]) == "Mon,Wed"


def test_format_times_combines_days_with_the_same_time() -> None:
    whens = [
        (SAT, 480, 120),
        *((d, 390, 90) for d in range(5)),
        (SUN, 480, 120),
        (MON, 1020, 60),
    ]
    assert format_times(whens) == ["Mon-Fri 06:30-08:00", "Mon 17:00-18:00", "Sat-Sun 08:00-10:00"]


def test_format_times_repeats_a_day_with_two_blocks_at_the_same_time() -> None:
    assert format_times([(MON, 60, 30), (MON, 60, 30), (TUE, 60, 30)]) == [
        "Mon-Tue 01:00-01:30",
        "Mon 01:00-01:30",
    ]


def test_formatted_times_parse_back() -> None:
    whens = [(d, 1320, 480) for d in (MON, WED, THU, SUN)] + [(SAT, 0, 1440)]
    parsed = parse_times(format_times(whens), "times")
    assert sorted(parsed) == sorted(whens)
