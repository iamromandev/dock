"""The dub command over stdio: a stand-in host answers llm.chat, fake Whisper and narrate servers answer over HTTP."""

import json
import os
import time

import pytest
from conftest import wait_until
from test_mix import ff, make_video, streams

from commands import run as dub_run
from plugkit.cancel import Failure


def make_long(path):
    ff("-f", "lavfi", "-i", "color=size=16x16:rate=1:duration=1860", "-f", "lavfi", "-i", "anullsrc=d=1860:r=8000",
       "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-b:a", "8k", str(path))


def make_audio_only(path):
    ff("-f", "lavfi", "-i", "sine=duration=2", str(path))


def said(h):
    """What the command told as errors."""
    return " ".join(h.logs("error"))


def calls(h):
    return len(h.whisper.requests), len(h.narrate.requests), len(h.llm)


@pytest.mark.parametrize(("name", "make", "message"), [
    ("long.mp4", make_long, "long.mp4 is 31:00; dub handles up to 30:00"),
    ("song.mp4", make_audio_only, "has no video stream"),
    ("clip.avi", make_video, "must be one of"),
])
def test_unfit_files_are_refused_before_any_server_call(host, name, make, message):
    # Bug caught: a too long, audio-only or unsupported file reaching Whisper, the model or narrate.
    h = host()
    make(h.inn / name)
    answer = h.run({"video": name, "to": "es"})
    assert message in said(h) + str(answer.get("error", ""))
    assert calls(h) == (0, 0, 0) and h.files() == []


def test_no_speech_fails_without_a_file_or_a_model_call(host):
    # Bug caught: an empty or silent video producing a file, or a model call with nothing to translate.
    h = host(segments=((0.0, 1.0, "[Music]"),))
    make_video(h.inn / "talk.mp4")
    h.run({"video": "talk.mp4", "to": "es"})
    assert "no speech found" in said(h)
    assert h.llm == [] and h.narrate.requests == [] and h.files() == [] and h.temp_left() == []


def test_the_spoken_language_may_not_be_the_target(host):
    # Bug caught: dubbing English into English after the detection.
    h = host(language="es")
    make_video(h.inn / "talk.mp4")
    h.run({"video": "talk.mp4", "to": "es"})
    assert "already es" in said(h)
    assert h.llm == [] and h.narrate.requests == []


def test_without_a_detected_language_the_message_says_to_pass_from():
    # Bug caught: an empty "language" in the message, or the same-language check passing on None.
    with pytest.raises(Failure, match="--from"):
        dub_run.source_language(None, None, "es")
    assert dub_run.source_language(None, "en", "es") == "en"
    assert dub_run.source_language("en", None, "es") == "en"


def test_a_full_run_dubs_the_video_and_keeps_its_streams(host):
    # Bug caught: wrong voice, language, text or slot; changed video; no progress or stage logs; temp files left.
    h = host(seconds=(0.5, 1.0))
    make_video(h.inn / "talk.mp4")
    answer = h.run({"video": "talk.mp4", "to": "es", "from": "en"})
    assert answer["result"]["exit_code"] == 0, answer
    assert h.files() == ["talk-es.mp4"]
    assert streams(h.cwd / "talk-es.mp4") == {"video": "h264", "audio": "aac"}
    assert [p for p, _ in h.whisper.requests] == ["/transcribe?language=en"]
    spoken = [json.loads(b) for _, b in h.narrate.requests]
    assert [(s["text"], s["voice"], s["lang"]) for s in spoken] == [
        ("ES hello there", "ef_dora", "es"), ("ES how are you", "ef_dora", "es")]
    said = " ".join(h.logs("info"))
    assert all(stage in said for stage in ("transcribing", "translating", "voicing", "mixing"))
    bars = h.bars()
    assert bars == sorted(bars) and bars[-1] == 100
    assert {0, 10, 20, 40, 70, 80} <= set(bars)  # the 10% steps of the stages and of the lines
    assert h.temp_left() == []


def test_the_output_name_is_free_and_an_existing_o_name_fails(host):
    # Bug caught: overwriting an earlier dub, or an -o name that is taken being renumbered.
    h = host()
    make_video(h.inn / "talk.mp4")
    (h.cwd / "talk-es.mp4").write_bytes(b"old")
    (h.cwd / "mine.mp4").write_bytes(b"mine")
    assert h.run({"video": "talk.mp4", "to": "es"})["result"]["exit_code"] == 0
    assert h.files() == ["mine.mp4", "talk-es-2.mp4", "talk-es.mp4"]
    taken = host()
    taken.run({"video": "talk.mp4", "to": "es", "output": "mine"})
    assert "mine.mp4 already exists" in said(taken) and calls(taken) == (0, 0, 0)
    assert (h.cwd / "mine.mp4").read_bytes() == b"mine" and (h.cwd / "talk-es.mp4").read_bytes() == b"old"


def test_cancel_while_voicing_leaves_no_output_and_no_temp_dir(host):
    # Bug caught: a .part file or temp folder left after a cancel.
    h = host()
    make_video(h.inn / "talk.mp4")
    h.narrate.block = True
    h.start({"video": "talk.mp4", "to": "es"})
    assert wait_until(h.narrate.blocked.is_set)
    h.send(method="cancel")
    answer = h.answer()
    h.finish()
    assert answer["error"]["code"] == -32800
    assert wait_until(lambda: h.files() == [] and h.temp_left() == [])


def test_narrate_being_down_names_the_narrate_server_before_any_work(host):
    # Bug caught: a bare connection error, or the audio transcribed and translated before narrate is found down.
    h = host()
    make_video(h.inn / "talk.mp4")
    h.narrate.close()
    h.run({"video": "talk.mp4", "to": "es"})
    assert "cannot reach the narrate server" in said(h) and "DOCK_NARRATE_URL" in said(h)
    assert h.whisper.requests == []  # found out before the audio was sent to Whisper
    assert h.files() == [] and h.temp_left() == []



def test_stale_part_files_of_dub_are_swept_and_nothing_else(host):
    # Bug caught: a killed run's .part stays forever, or the sweep removes a recent part, an -o part, a stranger's file or a link.
    h = host()
    make_video(h.inn / "talk.mp4")
    old = time.time() - 2 * 86400
    stale = [".vid-es.mp4.deadbeef.part", ".vid-zh-2.mkv.0123abcd.part"]
    keep = {".vid-es.mp4.cafebabe.part": time.time(), ".mine.mp4.deadbeef.part": old, ".vid-xx.mp4.deadbeef.part": old,
            "vid-es.mp4.deadbeef.part": old, ".vid-es.mp4.deadbeef.part.bak": old, ".vid-es.mp4.nothex12.part": old}
    for name in [*stale, *keep]:
        (h.cwd / name).write_text("x")
        when = keep.get(name, old)
        os.utime(h.cwd / name, (when, when))
    (h.cwd / ".link-es.mp4.deadbeef.part").symlink_to(h.inn / "talk.mp4")
    os.utime(h.cwd / ".link-es.mp4.deadbeef.part", (old, old), follow_symlinks=False)
    assert h.run({"video": "talk.mp4", "to": "es"})["result"]["exit_code"] == 0
    assert set(h.files()) == {*keep, ".link-es.mp4.deadbeef.part", "talk-es.mp4"}
    assert (h.inn / "talk.mp4").exists()


@pytest.mark.parametrize(("seconds", "said_text", "not_said"), [
    ((0.5, 5.0), "1 line cut off at the end of the video", "run over the next line"),
    ((3.0, 0.5), "run over the next line", "cut off at the end"),
])
def test_a_last_line_cut_off_and_an_overlap_are_reported_apart(host, seconds, said_text, not_said):
    # Bug caught: a clip cut off at the video's end reported as an overlap with a line that does not exist (or the reverse).
    h = host(seconds=seconds)
    make_video(h.inn / "talk.mp4")
    assert h.run({"video": "talk.mp4", "to": "es"})["result"]["exit_code"] == 0
    warnings = " ".join(h.logs("warn"))
    assert said_text in warnings and not_said not in warnings


def test_the_target_language_must_be_offered_by_the_narrate_server_before_any_work(host):
    # Bug caught: a whole transcription and translation done for a language the narrate server cannot speak.
    h = host(offers=("en", "fr"))
    make_video(h.inn / "talk.mp4")
    h.run({"video": "talk.mp4", "to": "es"})
    assert "the narrate server cannot speak es (it offers: en, fr)" in said(h)
    assert calls(h) == (0, 0, 0) and h.files() == [] and h.temp_left() == []
