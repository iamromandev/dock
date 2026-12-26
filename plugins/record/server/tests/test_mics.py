"""The list of microphones, from saved output of ffmpeg and system_profiler."""

import pytest

import mics
from errors import Refusal
from rig import BUILT_IN, USB


def test_the_microphones_are_listed_with_the_default_marked_and_none_is_opened(fakes):
    assert mics.listing(fakes.programs) == [
        {"id": USB, "name": "USB [desk]: Mic", "default": False},
        {"id": BUILT_IN, "name": "MacBook Pro Microphone", "default": True},
        {"id": "Old Mic", "name": "Old Mic", "default": False},  # an ffmpeg that shows no uid
    ]
    assert fakes.recordings() == []


def test_without_a_known_default_none_is_marked(fakes):
    for profile in ("", "[]", '{"SPAudioDataType": [{"_items": [{"_name": "Speakers"}]}]}'):
        fakes.profile.write_text(profile)
        assert [m["default"] for m in mics.listing(fakes.programs)] == [False] * 3, profile


def test_microphones_of_one_name_are_numbered_and_none_of_them_is_taken_as_the_default(fakes):
    fakes.devices.write_text("[x @ 0x1] AVFoundation audio devices:\n[x @ 0x1] [0] MacBook Pro Microphone  [uid:a]\n"
                             "[x @ 0x1] [1] USB  [uid:u]\n[x @ 0x1] [2] MacBook Pro Microphone  [uid:b]\n")
    assert [(m["id"], m["name"], m["default"]) for m in mics.listing(fakes.programs)] == [
        ("a", "MacBook Pro Microphone (1)", False), ("u", "USB", False), ("b", "MacBook Pro Microphone (2)", False)]


def test_a_name_with_an_odd_line_separator_stays_whole(fakes):
    fakes.devices.write_text("[x @ 0x1] AVFoundation audio devices:\n[x @ 0x1] [0] My\u2028odd\x85Mic  [uid:a]\n")
    assert [(m["id"], m["name"]) for m in mics.listing(fakes.programs)] == [("a", "My\u2028odd\x85Mic")]


def test_a_mac_without_a_microphone_gives_an_empty_list(fakes):
    fakes.devices.write_text("[x @ 0x1] AVFoundation video devices:\n[x @ 0x1] [0] Camera  [uid:c]\n"
                             "[x @ 0x1] AVFoundation audio devices:\nError opening input files: Input/output error\n")
    assert mics.listing(fakes.programs) == []


def test_an_ffmpeg_that_cannot_use_microphones_is_refused(fakes):
    fakes.devices.write_text("Unknown input format: 'avfoundation'\n")
    with pytest.raises(Refusal, match="brew install ffmpeg") as e:
        mics.listing(fakes.programs)
    assert e.value.status == 501
