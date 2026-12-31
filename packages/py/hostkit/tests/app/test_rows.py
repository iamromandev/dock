"""The `rows` notification and the button extra of prompt_user. No runtime needed."""

import pytest

from hostkit import uimsg

BIDI = "\u202e"
FFFD = "\ufffd"


def rows(columns=("a", "b"), data=(("x", 1),), **more) -> dict:
    return uimsg.rows({"id": "t", "columns": list(columns), "rows": [list(r) for r in data], **more})


# AC5, NFR4. Bug caught: an escape or a bidi override reaches a client in a cell or a column name.
def test_rows_are_cleaned_and_numbers_become_text():
    assert rows([f"a{BIDI}", "b"], [["\x1b[1m", 2.5]], title="ignored") == {
        "id": "t",
        "columns": [f"a{FFFD}", "b"],
        "rows": [[f"{FFFD}[1m", "2.5"]],
    }


# R6. Bug caught: a limit that is off by one, so 1,000 rows or 64 columns are refused.
def test_rows_at_the_limits_pass():
    columns = [f"c{n}" for n in range(64)]
    assert len(rows(columns, [["x"] * 64] * 1000)["rows"]) == 1000


# AC5, R6. Bug caught: a table that is too large or uneven is passed on, and a client indexes past a row's end.
@pytest.mark.parametrize(
    "columns, data",
    [
        (["a"], [["x"]] * 1001),
        ([f"c{n}" for n in range(65)], []),
        (["a", "b"], [["only one"]]),
        (["a"], [["x", "too many"]]),
        (["a", "a"], []),
        (["a", ""], []),
        (["a"], [[None]]),
    ],
    ids=["1001 rows", "65 columns", "short row", "long row", "repeated column", "empty column", "null cell"],
)
def test_bad_rows_are_refused(columns, data):
    with pytest.raises(uimsg.Invalid):
        rows(columns, data)


# NFR4. Bug caught: the id is the one part of a rows message that reaches the client uncleaned.
@pytest.mark.parametrize("table", ["a\x1b", f"a{BIDI}"], ids=ascii)
def test_an_id_with_hidden_characters_is_refused(table):
    with pytest.raises(uimsg.Invalid):
        uimsg.rows({"id": table, "columns": ["a"], "rows": []})


# R24. Bug caught: a part of a button question is lost or reaches the client uncleaned.
def test_a_button_question_keeps_its_parts_cleaned():
    p = {"prompt": "?", "kind": "button", "label": f"Stop{BIDI}", "message": "m\x1b", "elapsed": 0, "cancel": "c"}
    assert uimsg.button(p) == {
        "kind": "button",
        "label": f"Stop{FFFD}",
        "message": f"m{FFFD}",
        "elapsed": 0,
        "cancel": "c",
    }
    assert uimsg.button({"kind": "button", "label": "Start"}) == {"kind": "button", "label": "Start"}


# R24. Bug caught: a wrong label or time fails the question, or a clock starts from nonsense.
@pytest.mark.parametrize(
    "more",
    [
        {"label": None},
        {"label": ""},
        {"label": " \n\t"},
        {"label": 5},
        {"label": "x" * 65},
        {"elapsed": float("nan")},
        {"elapsed": float("inf")},
        {"elapsed": True},
        {"elapsed": -1},
        {"elapsed": 864_001},
        {"elapsed": 10**400},
        {"elapsed": "3"},
    ],
    ids=str,
)
def test_a_button_with_a_wrong_label_or_time_counts_as_absent(more):
    assert uimsg.button({"kind": "button", "label": "Stop", **more}) == {}


# R24. Bug caught: a wrong optional text costs the whole button, or is passed on.
@pytest.mark.parametrize("key", ["message", "cancel"])
@pytest.mark.parametrize("value", [5, "x" * 301, "", " "])  # an empty one would hide the prompt
def test_a_wrong_message_or_cancel_text_is_left_out(key, value):
    assert uimsg.button({"kind": "button", "label": "Stop", key: value}) == {"kind": "button", "label": "Stop"}
