"""What the user reads."""

import pytest

from clients.client import Found, Item, Outcome
from text import units, view


def item(name, size, category="dev", state="selected", reason=None, path=None):
    return Item(id=name, category=category, name=name, path=path or f"/Users/me/{name}", size=size, state=state,
                reason=reason)


UV = item("uv", 3_200_000_000, state="in use", reason="in use by uv")
GO = item("Go", 1_100_000_000)
BREW = item("Homebrew", 400_000_000, "brew", state="not selected")


@pytest.mark.parametrize("size, text", [
    (0, "0 B"), (999, "999 B"), (1500, "1.5 kB"), (999_999, "1.0 MB"), (2_400_000_000, "2.4 GB"), (10**16, "10000.0 TB"),
])
def test_sizes_are_in_the_units_of_the_finder(size, text):
    assert units.size(size) == text


def test_the_list_shows_every_item_and_the_totals():
    assert view.found(Found([UV, GO, BREW], [])).splitlines() == [
        "#  category  name          size  state         path",
        "1  dev       uv          3.2 GB  in use by uv  ~/uv",
        "2  dev       Go          1.1 GB  selected      ~/Go",
        "3  brew      Homebrew  400.0 MB  not selected  ~/Homebrew",
        "",
        "dev: 4.3 GB in 2 items",
        "brew: 400.0 MB in 1 item",
        "total: 4.7 GB in 3 items, 1.1 GB of it selected",
    ]


def test_the_rows_say_what_is_ticked_and_what_cannot_be_chosen():
    odd = item("x\n9", 1, "apps", "not selected", "a part of it cannot be read")
    assert view.rows([UV, GO, odd]) == [
        {"key": "1", "cells": ["uv", "~/uv"], "group": "dev", "size": UV.size, "blocked": "in use by uv"},
        {"key": "2", "cells": ["Go", "~/Go"], "group": "dev", "size": GO.size, "ticked": True},
        {"key": "3", "cells": [r"x\n9", r"~/x\n9 (a part of it cannot be read)"], "group": "apps", "size": 1,
         "ticked": False},
    ]


@pytest.mark.parametrize("state, reason, shown", [
    ("in use", "cannot check what is in use", "in use: cannot check what is in use  ~/uv"),
    ("not selected", "a part of it cannot be read", "not selected  ~/uv (a part of it cannot be read)"),
])
def test_the_list_says_why_an_item_is_not_selected(state, reason, shown):
    assert f"  {shown}\n" in view.found(Found([item("uv", 1, state=state, reason=reason)], []))


def test_the_folders_that_were_skipped_are_named_with_the_reason_and_a_long_list_is_cut():
    skipped = [{"path": f"/Users/me/{n}", "reason": "permission denied"} for n in range(view.SKIPPED + 2)]
    lines = view.found(Found([], skipped)).splitlines()
    assert lines[:2] == ["Skipped, and not in the sizes:", "  ~/0: permission denied"]
    assert lines[-1] == "  and 2 more"


@pytest.mark.parametrize("name, shown", [
    ("x\n9  fake\udcff", r"x\n9 ␣fake\udcff"),
    (" a   b ", "␣a ␣␣b␣"),  # one that ends the line would not be seen either
    ("a\u3164\u2800\u115f\u1160\u034f\ufe0f\u00a0\u200b\u202e\U000e0100",
     r"a\u3164\u2800\u115f\u1160\u034f\ufe0f\xa0\u200b\u202e\U000e0100"),
    ("a␣\\u3164", r"a\u2423\\u3164"),  # what stands for something else is not taken for the real thing
    ("Été e\u0301 日本 한글 😀👍🏽 ❤\ufe0f 1\ufe0f\u20e3.mov", "Été e\u0301 日本 한글 😀👍🏽 ❤\ufe0f 1\ufe0f\u20e3.mov"),
])
def test_what_cannot_be_seen_in_a_name_is_made_visible(name, shown):
    """A name must not add a line, fake a row where the terminal wraps, or look like another one."""
    odd = item(name, 1, "apps", "not selected", reason=name)
    row = view.found(Found([odd], [{"path": "/x", "reason": name}])).splitlines()
    assert row[1].startswith(f"1  apps      {shown}") and row[1].endswith(f"/{shown} ({shown})")
    assert row[-1] == f"  /x: {shown}"
    assert view.result([Outcome(odd, "failed", name, 0)]).splitlines()[0].endswith(f"/{shown}: {shown}")


def test_the_result_has_a_line_for_each_item_and_the_total():
    done = [Outcome(GO, "moved", None, GO.size), Outcome(UV, "skipped", "in use by uv", 0),
            Outcome(BREW, "failed", "no permission", 0)]
    assert view.result(done).splitlines() == [
        "moved to the Trash: Go (1.1 GB)",
        "skipped: uv: in use by uv",
        "failed: Homebrew: no permission",
        "Moved 1 of 3 items (1.1 GB) to the Trash. The space is freed once you empty the Trash.",
    ]


def test_the_result_does_not_count_a_file_that_has_other_names():
    linked = item("a", 7000, "large", "not selected", "the same file has 2 names (hard links), so ...")
    moved = Outcome(linked, "moved", None, 7000)
    lines = view.result([Outcome(GO, "moved", None, GO.size), moved]).splitlines()
    assert lines[1] == "moved to the Trash: ~/a (7.0 kB, but it frees no space while its other names exist)"
    assert lines[2] == ("Moved 2 of 2 items (1.1 GB) to the Trash. The space is freed once you empty the Trash. "
                        "Not counted: a file with hard links frees no space while its other names exist.")
    assert view.result([moved]).splitlines()[1] == (
        "Moved 1 of 1 item to the Trash. A file with hard links frees no space while its other names exist.")


def test_large_files_are_listed_without_what_is_the_same_for_all():
    text = view.found(Found([item("a.mov", 5, "large", "not selected")], [], 3))
    assert text.splitlines() == [
        "#  size  state         path",
        "1   5 B  not selected  ~/a.mov",
        "",
        "total: 5 B in 1 item",
        "",
        "3 more files matched and are not in this list. Raise --min-mb or --days, or name a smaller folder.",
    ]


def test_deleted_items_need_no_emptying_of_the_trash():
    assert view.result([Outcome(GO, "deleted", None, GO.size)]).splitlines() == [
        "deleted: Go (1.1 GB)", "Deleted 1 of 1 item (1.1 GB)."]
