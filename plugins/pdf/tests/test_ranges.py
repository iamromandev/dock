"""Page ranges: 1-based text in, 0-based indexes out."""

import pytest
from pdf.ranges import parse_ranges
from plugkit.cancel import Failure


# bug caught: an off-by-one between 1-based text and 0-based indexes, or a range that drops its end page
@pytest.mark.parametrize("text,expected", [
    ("1", [0]),
    ("1,3", [0, 2]),
    ("2-4", [1, 2, 3]),
    ("4-2", [3, 2, 1]),
    ("3-", [2, 3, 4]),
    ("1, 3-4 ,1", [0, 2, 3, 0]),
    ("5-", [4]),
])
def test_valid_ranges(text, expected):
    assert parse_ranges(text, 5) == expected


# bug caught: a bad part is accepted, or the error does not say which part is wrong
@pytest.mark.parametrize("text,part", [
    ("0", "0"),
    ("1,6", "6"),
    ("2-9", "2-9"),
    ("0-2", "0-2"),
    ("a", "a"),
    ("1,,2", ""),
    ("-3", "-3"),
    ("1-2-3", "1-2-3"),
    ("", ""),
])
def test_bad_ranges_name_the_part(text, part):
    with pytest.raises(Failure) as e:
        parse_ranges(text, 5)
    assert f"'{part}'" in str(e.value) and str(e.value).startswith("pdf: ")


# bug caught: a huge repeat or number builds a giant list, or is accepted without naming the limit
def test_the_total_is_capped_while_parsing():
    with pytest.raises(Failure, match="DOCK_PDF_MAX_PAGES=10"):
        parse_ranges("1-5," * 100, 5, limit=10)
    with pytest.raises(Failure, match="DOCK_PDF_MAX_PAGES=10"):
        parse_ranges("1-9999999", 9999999, limit=10)  # fails before any list of 10 million is built
    assert parse_ranges("1-5,1-5", 5, limit=10) == [0, 1, 2, 3, 4] * 2


def test_a_very_long_number_is_refused_naming_the_part():
    with pytest.raises(Failure) as e:
        parse_ranges("9" * 5000, 5)
    assert str(e.value).startswith("pdf: ") and len(str(e.value)) < 200
