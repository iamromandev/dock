"""The name of the Markdown file, what it holds, and that it never replaces another."""

import os
import threading

import pytest
from plugkit.cancel import Call, Cancelled, Failure
from plugkit.files import Outputs

from files import result
from files.sources import Source
from text.entry import Entry

DRUM = Entry("A red drum on a floor.", ("drum", "red", "music"), "")


def source(stem):
    return Source(f"/in/{stem}.png", f"{stem}.png", stem, "", 1)


@pytest.fixture
def save(tmp_path):
    def go(stem, entries=None, call=None):
        with Outputs() as outputs:
            path = result.save(outputs, str(tmp_path), stem, entries or [(source("a"), DRUM)], call or Call())
        assert os.path.dirname(path) == str(tmp_path)
        return os.path.basename(path)
    return go


def test_the_name_of_the_file(subtests):  # AC10
    for output, folder, images, name in (
            (None, "Holiday", ["a", "b"], "Holiday-descriptions"),
            (None, "Holiday", ["a"], "Holiday-descriptions"),
            (None, None, ["sign"], "sign-description"),
            (None, None, ["a", "b"], "descriptions"),
            ("trip", "Holiday", ["a"], "trip"),
            ("trip.md", None, ["a"], "trip"),
            ("v1.2", None, ["a", "b"], "v1.2"),
            (None, "two\nlines\x1b", ["a", "b"], "two lines-descriptions"),  # the name of a folder can hold anything
            (None, "é" * 120, ["a"], "é" * 92 + "-descriptions")):  # with .md at most 200 bytes, and no half letter
        with subtests.test(name):
            assert result.stem(output, folder, images) == name


def test_a_taken_name_gets_the_next_free_number(save, tmp_path):  # AC10
    # Catches an older file that is replaced, and the number put after the extension.
    (tmp_path / "trip.md").write_text("mine")
    (tmp_path / "trip-2.md").symlink_to("nowhere")
    assert (save("trip"), save("trip")) == ("trip-3.md", "trip-4.md")
    assert (tmp_path / "trip.md").read_text() == "mine"
    assert len(os.listdir(tmp_path)) == 4


def test_a_name_taken_by_another_run_at_the_last_moment_gets_the_next_number(save, tmp_path, monkeypatch):
    # Catches a run of hours that ends with "already exists" when two runs finish together.
    (tmp_path / ".trip.md.part").write_text("of the other run")
    real = os.link

    def link(part, path):
        if path.endswith("trip-2.md"):
            (tmp_path / "trip-2.md").write_text("of the other run")
        real(part, path)

    monkeypatch.setattr(os, "link", link)
    assert save("trip") == "trip-3.md"
    assert (tmp_path / "trip-2.md").read_text() == (tmp_path / ".trip.md.part").read_text() == "of the other run"
    assert sorted(os.listdir(tmp_path)) == [".trip.md.part", "trip-2.md", "trip-3.md"]


def test_the_file_is_the_entries_in_order_and_nothing_else(save, tmp_path):
    # Catches a title line, which find would return as a passage of its own.
    save("trip", [(source("b"), DRUM), (source("a"), Entry("A sign on a wall.", ("sign", "wall", "red"), "STOP"))])
    assert (tmp_path / "trip.md").read_text() == (
        "## b.png\n\nA red drum on a floor.\n\nKeywords: drum, red, music\n\n"
        "## a.png\n\nA sign on a wall.\n\nKeywords: sign, wall, red\n\nText: STOP\n")


def test_a_failure_or_a_cancel_writes_nothing(save, tmp_path):  # AC22
    # Catches an endless search for a free name in a folder that can't be written.
    call = Call()
    call.stop()
    with pytest.raises(Cancelled):
        save("trip", call=call)
    assert os.listdir(tmp_path) == []
    os.rmdir(tmp_path)
    failed = []

    def run():
        with pytest.raises(Failure, match=r"^cannot write trip\.md: "):
            save("trip")
        failed.append(True)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(10)
    assert failed == [True]
