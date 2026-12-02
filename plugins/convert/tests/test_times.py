"""parse_time: ss[.ms], mm:ss and hh:mm:ss to seconds."""

import pytest

from text.times import parse_time


@pytest.mark.parametrize(("text", "seconds"), [
    ("90", 90.0), ("1.5", 1.5), ("0", 0.0), ("01:30", 90.0), ("1:30.25", 90.25), ("1:02:03", 3723.0), ("00:00:00.5", 0.5),
])
def test_valid_forms(text, seconds):
    # Bug caught: a colon form read as plain seconds, or the fraction dropped.
    assert parse_time(text) == pytest.approx(seconds)


@pytest.mark.parametrize("text", ["", "abc", "-1", "1:75", "1:2:3:4", "1e3", " 5", "inf", "5.", ".5", "1:60", "1::2", "९"])
def test_malformed_times_raise(text):
    # Bug caught: float() accepting "inf", "1e3" or a negative; minutes or seconds of 60+ accepted.
    with pytest.raises(ValueError):
        parse_time(text)
