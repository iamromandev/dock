"""Reading the numbers the user chose."""

import pytest

from text import select


@pytest.mark.parametrize("text, chosen", [
    ("", None), ("  ", None), ("none", []), ("ALL", [1, 2, 4, 5]), ("2", [2]), ("1,4-5", [1, 4, 5]),
    (" 5, 1 ,1", [1, 5]),
])
def test_a_selection_becomes_numbers(text, chosen):
    assert select.parse(text, 5, blocked={3}) == chosen


@pytest.mark.parametrize("text, word", [
    ("1,x", "'x'"), ("6", "'6'"), ("0", "'0'"), ("4-2", "'4-2'"), ("1-99999999999999", "'1-99999999999999'"),
    ("1,,2", "''"), ("-1", "'-1'"), ("²", "'²'"), ("all,1", "'all'"),
])
def test_a_wrong_selection_names_the_wrong_word(text, word):
    with pytest.raises(select.Wrong, match="1 to 5") as e:
        select.parse(text, 5)
    assert word in str(e.value)


@pytest.mark.parametrize("text", ["3", "2-4"])
def test_an_item_in_use_cannot_be_chosen(text):
    with pytest.raises(select.Wrong, match="3 is in use"):
        select.parse(text, 5, blocked={3})
