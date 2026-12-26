"""The numbers and names the user reads."""

import pytest

from text import times
from text.clean import clean


@pytest.mark.parametrize("seconds, clock, length", [
    (192.9, "3:12", "3:12"), (3845, "1:04:05", "1 h 04 min"),
])
def test_times_are_short(seconds, clock, length):
    assert (times.clock(seconds), times.length(seconds)) == (clock, length)


def test_a_name_stays_on_one_line_with_what_is_hidden_made_visible():
    assert clean("Anna\u2019s  AirPods\n\x1b[2J\u202e") == "Anna\u2019s AirPods \\x1b[2J\\u202e"
    assert clean("x" * 300) == "x" * 99 + "\u2026" and clean(" \n") == "(no name)"
