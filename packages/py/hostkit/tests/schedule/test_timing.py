"""Timing: parsing, describing and the next due time. Every time is passed in; zones are explicit."""

import os
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from hostkit.timing import Timing, describe, next_after, parse

BERLIN = ZoneInfo("Europe/Berlin")


def at(*parts: int, zone=BERLIN) -> float:
    return datetime(*parts, tzinfo=zone).timestamp()


@pytest.mark.parametrize(
    "words, expected, text",
    [
        (["--at", "02:00"], Timing("at", minute=120), "at 02:00"),
        (["--daily", "07:30"], Timing("daily", minute=450), "daily 07:30"),
        (["--weekly", "fri,mon", "07:30"], Timing("weekly", minute=450, days=(0, 4)), "weekly mon,fri 07:30"),
        (["--every", "6h"], Timing("every", seconds=21600), "every 6h"),
        (["--every", "5m"], Timing("every", seconds=300), "every 5m"),
        (["--every", "30d"], Timing("every", seconds=30 * 86400), "every 30d"),
    ],
)
def test_each_kind_parses_and_describes_leaving_the_command(words, expected, text):
    got, rest = parse([*words, "news", "topic=x"])
    assert (got, rest, describe(got)) == (expected, ["news", "topic=x"], text)


@pytest.mark.parametrize(
    "words",
    [
        ["news"],
        ["--daily", "07:30", "--at", "02:00", "news"],
        ["--at", "25:00", "news"],
        ["--daily"],
        ["--weekly", "foo", "07:30", "news"],
        ["--every", "1m", "news"],
        ["--every", "31d", "news"],
    ],
)
def test_bad_timings_are_refused(words):
    with pytest.raises(ValueError):
        parse(words)


@pytest.mark.parametrize(
    "t, since, due",
    [
        (Timing("at", minute=120), at(2026, 12, 22, 23), at(2026, 12, 23, 2)),
        (Timing("daily", minute=450), at(2026, 12, 23, 7, 30), at(2026, 12, 24, 7, 30)),
        (Timing("weekly", minute=450, days=(0, 4)), at(2026, 12, 22, 23), at(2026, 12, 25, 7, 30)),
        (Timing("every", seconds=21600), at(2026, 12, 22, 23), at(2026, 12, 23, 5)),
    ],
)
def test_next_time_is_strictly_after_since(t, since, due):
    assert next_after(t, since, since, BERLIN) == due


def test_a_time_daylight_saving_skips_runs_at_the_first_valid_minute():
    since = at(2027, 3, 27, 12)
    assert next_after(Timing("daily", minute=150), since, since, BERLIN) == at(2027, 3, 28, 3)


def test_a_repeated_time_runs_only_the_first_time():
    since = at(2027, 10, 30, 12)
    first = next_after(Timing("daily", minute=150), since, since, BERLIN)
    assert first == datetime(2027, 10, 31, 0, 30, tzinfo=ZoneInfo("UTC")).timestamp()
    assert next_after(Timing("daily", minute=150), first, since, BERLIN) == at(2027, 11, 1, 2, 30)


def test_without_a_zone_clock_times_follow_the_local_one():
    # zone, the day 02:00 is skipped, the day an hour repeats, a time in that hour
    zones = [
        ("Europe/Berlin", (2027, 3, 28), (2027, 10, 31), (2, 30)),
        ("America/New_York", (2027, 3, 14), (2027, 11, 7), (1, 30)),
    ]
    old = os.environ.get("TZ")
    try:
        for name, spring, autumn, (hour, minute) in zones:
            os.environ["TZ"] = name
            time.tzset()
            zone = ZoneInfo(name)

            def due(clock, since):
                return next_after(Timing("daily", minute=clock), since, 0.0)

            normal = due(450, at(2026, 12, 22, 23, zone=zone))
            assert normal == at(2026, 12, 23, 7, 30, zone=zone)
            skipped = due(150, at(*spring, 0, zone=zone))
            assert skipped == at(*spring, 3, zone=zone)
            repeated = hour * 60 + minute
            first = due(repeated, at(*autumn, 0, zone=zone))
            assert first == at(*autumn, hour, minute, zone=zone)  # fold=0: the first of the two
            assert due(repeated, first) > first + 23 * 3600
    finally:
        if old is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = old
        time.tzset()


def test_every_keeps_its_grid_after_a_long_gap():
    created = 1_000_000.0
    got = next_after(Timing("every", seconds=300), created + 86400 * 3 + 17, created)
    assert got == created + 86400 * 3 + 300
