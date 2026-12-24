"""The `pick` request: checking the list a plugin sends and the answer a client gives. No runtime needed."""

import pytest

from hostkit import uimsg

ESC, BIDI, FFFD = "\x1b", "‮", "�"


def row(key="1", cells=("a", "b"), **kw):
    return {"key": key, "cells": list(cells), **kw}


def listing(*rows, columns=("name", "path"), **kw):
    return {"columns": list(columns), "rows": list(rows), **kw}


@pytest.mark.parametrize(
    ("params", "reason"),
    [
        (listing(*(row(str(i)) for i in range(1001))), "more than 1000"),
        (listing(columns=[str(i) for i in range(17)]), "columns"),
        (listing(columns=[]), "columns"),
        (listing(row(), row()), "repeated"),
        (listing(row(cells=("a",))), "one per column"),
        (listing(row(cells=("a", 3))), "one per column"),
        (listing(row(size=-1)), "size"),
        (listing(row(size=2**53)), "size"),
        (listing(row(size=True)), "size"),
        (listing(row(blocked="in use", ticked=True)), "blocked"),
        (listing(row(key="")), "key"),
        (listing(row(key="k" * 65)), "key"),
        (listing(row(key="a\nb")), "key"),
        (listing(row(ticked="yes")), "ticked"),
        (listing(row(group=3)), "group"),
        ({"columns": ["name"]}, "rows"),
        (listing("x"), "rows"),
    ],
)
def test_a_malformed_list_is_refused_with_the_reason(params, reason):
    # bug: a list the user can not answer safely (two rows under one key, a ticked row in use, ...) is shown
    with pytest.raises(uimsg.Invalid, match=reason):
        uimsg.pick(params)


def test_a_list_at_the_limits_is_taken():
    # bug: a limit that is off by one refuses the largest allowed list
    cells = [str(i) for i in range(16)]
    rows = [row(str(i), cells, size=2**53 - 1) for i in range(1000)]
    rows[0]["key"] = "k" * 64
    data = uimsg.pick(listing(*rows, columns=cells))
    assert (len(data["rows"]), len(data["columns"]), data["rows"][0]["size"]) == (1000, 16, 2**53 - 1)


def test_hostile_text_is_cleaned_and_empty_parts_count_as_absent():
    # bug: an escape or a right-to-left mark in a name reaches the screen, or "" shows as a reason
    evil = f"a\n{ESC}{BIDI}"
    data = uimsg.pick(
        listing(row(cells=(evil, ""), group=evil, blocked=evil), row("2", group="", blocked=""),
                columns=(evil, "c"), title=evil)
    )
    clean = f"a{FFFD * 3}"
    first, second = data["rows"]
    assert (data["title"], data["columns"][0], first["cells"][0], first["group"], first["blocked"]) == (clean,) * 5
    assert (second["group"], second["blocked"], second["size"], second["ticked"]) == (None, None, None, False)


def test_the_answer_is_the_chosen_keys_in_list_order_and_empty_differs_from_eof():
    # bug: the client's order reaches the plugin, or "nothing chosen" reads as the end of input
    data = uimsg.pick(listing(row("b"), row("a"), row("c")))
    assert uimsg.pick_answer(data, {"keys": ["c", "b"]}) == {"keys": ["b", "c"]}
    assert uimsg.pick_answer(data, {"keys": []}) == {"keys": []}
    assert uimsg.pick_answer(data, {"eof": True}) == {"eof": True}


@pytest.mark.parametrize(
    "answer",
    [{"keys": ["9"]}, {"keys": ["2"]}, {"keys": ["1", "1"]}, {"keys": "1"}, {"keys": [1]}, {}, {"eof": False}],
)
def test_a_wrong_answer_is_never_passed_on(answer):
    # bug: the plugin acts on a key it did not send, on a row in use, or twice on one row
    data = uimsg.pick(listing(row("1"), row("2", blocked="in use")))
    with pytest.raises(uimsg.Invalid):
        uimsg.pick_answer(data, answer)
