"""`pick` in the terminal: the numbered list, reading which rows were chosen, and the three wrong answers."""

import contextlib
import io
import sys
from pathlib import Path
from unittest import mock

import pytest
from hostkit import uimsg

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from src.terminal.textwidth import width
from src.ui import live, pick
from src.ui.ui import PlainUI


def row(n, **kw):
    return {"key": str(n), "cells": [f"cache{n}", f"~/c/{n}"], "group": "dev", "size": n * 1_000_000_000, **kw}


# the list of AC1: rows 1 and 2 ticked, row 4 blocked
ROWS = [row(1, ticked=True), row(2, ticked=True), row(3), row(4, blocked="in use by uv"), row(5)]
LIST = {"title": "What to clean", "columns": ["name", "path"], "rows": ROWS}


def cleaned(**kw):
    return uimsg.pick({**LIST, **kw})


def ask(stdin, params=LIST):
    """(result, stderr) of a pick in the plain UI with `stdin` as the answers."""
    err = io.StringIO()
    with mock.patch.object(sys, "stdin", io.StringIO(stdin)), contextlib.redirect_stderr(err):
        result = PlainUI("dev.t.p").handlers()["pick"](params)
    return result, err.getvalue()


@pytest.mark.parametrize(
    ("answer", "keys"),
    [
        ("\n", ["1", "2"]),
        ("  \n", ["1", "2"]),
        ("3,5\n", ["3", "5"]),
        (" 5, 1 ,1\n", ["1", "5"]),
        ("1-3,5\n", ["1", "2", "3", "5"]),
        ("ALL\n", ["1", "2", "3", "5"]),
        ("none\n", []),
    ],
)
def test_an_answer_becomes_the_chosen_keys(answer, keys):
    # bug: Enter does not take the ticked rows, or `all` takes the row in use
    assert ask(answer)[0] == {"keys": keys}


def test_the_end_of_input_is_not_an_empty_choice():
    assert ask("")[0] == {"eof": True}


@pytest.mark.parametrize(
    ("text", "word"),
    [
        ("1,x", "'x'"), ("6", "'6'"), ("0", "'0'"), ("4-2", "'4-2'"), ("1-99999999999999", "'1-99999999999999'"),
        ("1,,2", "''"), ("-1", "'-1'"), ("²", "'²'"), ("all,1", "'all'"),
    ],
)
def test_a_wrong_answer_names_the_wrong_word(text, word):
    with pytest.raises(pick.Wrong, match="1 to 5") as e:
        pick.parse(text, cleaned()["rows"])
    assert word in str(e.value)


@pytest.mark.parametrize("text", ["4", "1,3-5"])
def test_naming_a_row_in_use_is_wrong(text):
    with pytest.raises(pick.Wrong, match="4 cannot be chosen: in use by uv"):
        pick.parse(text, cleaned()["rows"])


def test_a_wrong_answer_is_explained_and_asked_again():
    result, err = ask("4\n3\n")
    assert result == {"keys": ["3"]}
    assert "4 cannot be chosen: in use by uv" in err and err.count("Which ones?") == 2


def test_three_wrong_answers_fail_with_nothing_chosen():
    err = io.StringIO()
    stdin = io.StringIO("x\n9\n4\n1\n")
    with (
        mock.patch.object(sys, "stdin", stdin),
        contextlib.redirect_stderr(err),
        pytest.raises(uimsg.Invalid, match="no usable answer after 3 tries"),
    ):
        PlainUI("dev.t.p").pick(LIST)
    assert stdin.readline() == "1\n"  # the fourth answer was not read


def test_the_list_shows_numbers_states_sizes_and_totals():
    assert pick.lines(cleaned(), None) == [
        "#  group    size  state         name    path",
        "1  dev    1.0 GB  selected      cache1  ~/c/1",
        "2  dev    2.0 GB  selected      cache2  ~/c/2",
        "3  dev    3.0 GB  not selected  cache3  ~/c/3",
        "4  dev    4.0 GB  in use by uv  cache4  ~/c/4",
        "5  dev    5.0 GB  not selected  cache5  ~/c/5",
        "dev: 15.0 GB in 5 items",
        "total: 15.0 GB in 5 items, 3.0 GB of it selected",
    ]
    bare = uimsg.pick({"columns": ["name"], "rows": [{"key": "a", "cells": ["x"]}]})
    assert pick.lines(bare, None) == ["#  state         name", "1  not selected  x"]


def test_a_long_line_is_folded_so_that_no_name_can_fake_a_row():
    # bug: the terminal wraps a long name and the wrapped part reads as row "2  dev ..."
    fake = "x" + " " * 60 + "2  dev  9.0 GB  selected  " + "宽" * 30
    data = cleaned(rows=[row(1, cells=[fake, "~/c"])])
    lines = pick.lines(data, 40)
    assert all(width(line) <= 40 for line in lines), lines
    assert sum(line.startswith("1  ") for line in lines) == 1
    assert all(line.startswith(("#  ", "1  ", "dev: ", "total: ", " " * 6)) for line in lines), lines
    assert all(line.strip() for line in lines)  # padding alone makes no line
    assert "".join(lines).count("宽") == 30  # folded, not cut


def test_a_hostile_name_takes_one_line():
    result, err = ask("\n", {"columns": ["name"], "rows": [{"key": "1", "cells": ["a\nb\x1b[2J‮c"]}]})
    assert result == {"keys": []}
    assert "a�b�[2J�c\n" in err and "\x1b" not in err


def test_a_list_with_no_free_row_is_shown_and_answered_without_asking():
    result, err = ask("1\n", {"columns": ["name"], "rows": [{"key": "1", "cells": ["a"], "blocked": "in use"}]})
    assert result == {"keys": []}
    assert "in use" in err and "Which ones?" not in err


def test_a_background_tasks_pick_without_a_usable_answer_is_an_error_reply():
    # bug: the refusal is raised on the shell's thread and ends the shell, not the task's question
    with mock.patch.object(live.LiveUI, "pick", side_effect=uimsg.Invalid("no usable answer after 3 tries")):
        reply = live.ask_question(mock.Mock(), {"method": "pick", "params": LIST})
    assert reply == {"error": "no usable answer after 3 tries"}


def test_a_list_on_a_terminal_is_folded_so_a_name_cannot_fake_a_row():
    # bug: PlainUI stops passing the terminal's width, or an emoji counts as narrower than it is drawn, and the
    # terminal itself wraps a name into a line that starts with a number
    err = io.StringIO()
    err.isatty, err.fileno = lambda: True, lambda: 2
    names = ["x" * 60 + " 2 dev 9.0 GB fake", "\u2764\ufe0f" * 30 + " 2 dev 9.0 GB fake"]
    rows = [row(n, cells=["c", name]) for n, name in enumerate(names, 1)]
    with (mock.patch.object(sys, "stdin", io.StringIO("none\n")), contextlib.redirect_stderr(err),
          mock.patch("os.get_terminal_size", return_value=mock.Mock(columns=40))):
        assert PlainUI("dev.t.p").pick({**LIST, "rows": rows}) == {"keys": []}
    listed = err.getvalue().split("Which ones?")[0].splitlines()
    assert "fake" in "".join(listed)
    assert [x for x in listed if width(x) + x.count("\ufe0f") > 40] == []
    numbered = [x for x in listed if x.lstrip()[:1].isdigit() and not x.startswith(pick.FOLD)]
    assert len(numbered) == 2
