"""Listing the microphones and choosing one."""

import pytest

from clients.client import Mic
from commands import mics
from conftest import MICS


def test_mics_lists_them_marks_the_default_and_records_nothing(dock):
    r = dock.run(action="mics")
    assert (r.exit_code, dock.helper.paths()) == (0, ["/mics"])
    assert r.text.splitlines() == ["MacBook Pro Microphone (default)", "Yeti USB \\x1b[2J", "Microsoft Teams Audio"]


def test_mic_chooses_the_one_whose_name_has_the_text(dock):
    r = dock.run("", "", mic="usb")
    assert dock.helper.bodies("/start")[0]["mic"] == "usb1" and "with Yeti USB \\x1b[2J (" in r.asked[0]


@pytest.mark.parametrize("text, words, names", [
    ("zzz", "no microphone has 'zzz'", ["MacBook", "Yeti", "Teams"]),
    ("MICRO", "more than one", ["MacBook", "Teams"]),
])
def test_a_text_that_does_not_choose_one_is_refused_with_the_names(dock, text, words, names):
    r = dock.run(mic=text)
    assert (r.exit_code, r.asked, dock.helper.paths()) == (1, [], ["/ready"]) and words in r.text
    assert [n for n in ("MacBook", "Yeti", "Teams") if n in r.text] == names


@pytest.mark.parametrize("found, words", [([], ["no microphone"]), ([{**m, "default": False} for m in MICS], ["--mic", "MacBook", "Teams"])])
def test_without_a_default_microphone_it_says_what_to_do(dock, found, words):
    dock.helper.answers["/ready"] = [(200, {"mics": found, "kept": []})]
    r = dock.run()
    assert (r.exit_code, r.asked, dock.helper.paths()) == (1, [], ["/ready"]) and [w for w in words if w not in r.text] == []


def test_a_full_name_wins_over_a_part_of_another():
    found = [Mic(str(n), name, False) for n, name in enumerate(["USB 2", "USB", "Yeti (1)", "Yeti (2)"])]
    assert [mics.choose(found, text).id for text in ("usb", "yeti (2)")] == ["1", "3"]
