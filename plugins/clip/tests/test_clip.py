"""The clip command (transcribe, pick, repair, cut, notes) over stdio: a stand-in host answers llm.chat and a fake
Whisper server answers over HTTP."""

import json
import os
import shutil
import socket
import threading
import time

import pytest
import subprocess

from conftest import ff, ffprobe, make_audio_only, make_video, needs_ffmpeg, needs_libass

pytestmark = needs_ffmpeg

SPEECH = ((0.0, 30.0, "first part"), (30.0, 60.0, "second part"), (60.0, 90.0, "third part"), (90.0, 120.0, "fourth part"))


PLAIN = {"no_captions": True}  # the host's ffmpeg may have no libass; the caption tests are gated


def moments(*picks):
    return json.dumps([{"first": f, "last": la, "title": t, "reason": f"{t} works"} for f, la, t in picks])


def reply_with(*picks):
    return lambda system, text: moments(*picks)


def make_long(path):
    from conftest import ff
    ff("-f", "lavfi", "-i", "color=size=16x16:rate=1:duration=7260", "-f", "lavfi", "-i", "anullsrc=d=7260:r=8000",
       "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-b:a", "8k", str(path))


def dead_url():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return f"http://127.0.0.1:{s.getsockname()[1]}"


def untouched(h):
    return h.whisper.requests == [] and h.llm == [] and h.files() == []


@pytest.mark.parametrize(("name", "make", "inputs", "message"), [
    ("long.mp4", make_long, {}, "long.mp4 is 02:01:00; clip handles up to 02:00:00"),
    ("song.mp4", make_audio_only, {}, "has no video stream"),
    ("talk.avi", make_video, {}, "must be one of"),
    ("talk.mp4", make_video, {"count": 0}, "--count must be"),
    ("talk.mp4", make_video, {"count": 11}, "--count must be"),
])
def test_unfit_requests_are_refused_before_any_server_call(host, name, make, inputs, message):
    # Bug caught: a too long, audio-only, unsupported or out-of-range request reaching Whisper or the model.
    h = host()
    make(h.inn / name)
    answer = h.run({"video": name, **inputs})
    assert message in h.said() + str(answer.get("error", ""))
    assert untouched(h)


def test_a_video_under_20_seconds_is_too_short(host):
    # Bug caught: a 10 s video being transcribed although no clip of 20 s fits.
    h = host()
    make_video(h.inn / "talk.mp4", 10)
    h.run({"video": "talk.mp4"})
    assert "too short for clips" in h.said()
    assert untouched(h)


def test_no_speech_fails_without_a_file_or_a_model_call(host):
    # Bug caught: a silent video producing a notes file, or a model call with an empty transcript.
    h = host(segments=((0.0, 5.0, "[Music]"),))
    make_video(h.inn / "talk.mp4")
    h.run({"video": "talk.mp4", **PLAIN})
    assert "no speech found" in h.said()
    assert h.llm == [] and h.files() == []


def test_the_notes_file_lists_the_picked_ranges_in_video_order(host):
    # Bug caught: a wrong time range, order, name or placeholder file name; a stage missing from the log.
    h = host(segments=SPEECH, reply=reply_with((3, 4, "Late one"), (1, 2, "Early one")))
    make_video(h.inn / "talk.mp4", 120)
    answer = h.run({"video": "talk.mp4", "count": 2, **PLAIN})
    assert answer["result"]["exit_code"] == 0, h.said()
    assert h.files() == ["talk-clip-1.mp4", "talk-clip-2.mp4", "talk-clips.md"]
    assert (h.cwd / "talk-clips.md").read_text() == (
        "# Clips: talk.mp4\n"
        "1. **Early one**, 00:00:00–00:01:00 (`talk-clip-1.mp4`)\n   Early one works\n"
        "2. **Late one**, 00:01:00–00:02:00 (`talk-clip-2.mp4`)\n   Late one works\n")
    said = " ".join(h.logs("info"))
    assert "transcribing" in said and "picking" in said and "cut clip 1 of 2" in said and "cut clip 2 of 2" in said
    assert "found" not in " ".join(h.logs("warn"))


def test_fewer_clips_than_asked_for_are_reported(host):
    # Bug caught: silently writing one clip when the default of three was asked for.
    h = host(segments=SPEECH, reply=reply_with((1, 2, "Only one")))
    make_video(h.inn / "talk.mp4", 120)
    h.run({"video": "talk.mp4", **PLAIN})
    assert "found 1 of 3 clips" in " ".join(h.logs("warn"))
    assert h.files() == ["talk-clip-1.mp4", "talk-clips.md"]


def test_no_moments_fail_without_a_file(host):
    # Bug caught: an empty notes file when the model finds nothing worth a clip.
    h = host(segments=SPEECH, reply=lambda system, text: "[]")
    make_video(h.inn / "talk.mp4", 120)
    h.run({"video": "talk.mp4", **PLAIN})
    assert "no clip-worthy moments found" in h.said()
    assert h.files() == []


def test_an_existing_notes_file_is_never_overwritten(host):
    # Bug caught: a second run replacing the first run's notes.
    h = host(segments=SPEECH, reply=reply_with((1, 2, "One")))
    make_video(h.inn / "talk.mp4", 120)
    (h.cwd / "talk-clips.md").write_text("mine")
    h.run({"video": "talk.mp4", **PLAIN})
    assert (h.cwd / "talk-clips.md").read_text().strip() == "mine"
    assert h.files() == ["talk-2-clip-1.mp4", "talk-2-clips.md", "talk-clips.md"]


def test_whisper_down_names_the_server(host):
    # Bug caught: a bare connection error that does not say which server to start.
    h = host(segments=SPEECH)
    h.env["DOCK_TRANSCRIBE_URL"] = dead_url()
    make_video(h.inn / "talk.mp4", 120)
    h.run({"video": "talk.mp4", **PLAIN})
    assert "transcribe server" in h.said()
    assert h.llm == [] and h.files() == []


@pytest.fixture(scope="session")
def wide(tmp_path_factory):
    """A 90 s 16:9 video with a tone, made once."""
    path = tmp_path_factory.mktemp("media") / "wide.mp4"
    ff("-f", "lavfi", "-i", "testsrc=size=320x180:rate=10:duration=90", "-f", "lavfi", "-i", "sine=duration=90",
       "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", str(path))
    return path


def seed(h, source, name="talk.mp4"):
    shutil.copy(source, h.inn / name)


def test_each_moment_becomes_a_vertical_h264_aac_clip_of_its_range_plus_padding(host, wide):
    # Bug caught: wrong size or codec, a cut that ignores the range or the 0.2 s padding.
    h = host(segments=SPEECH[:3], reply=reply_with((1, 1, "A"), (3, 3, "C")))
    seed(h, wide)
    assert h.run({"video": "talk.mp4", "count": 2, **PLAIN})["result"]["exit_code"] == 0
    for n, expected in ((1, 30.2), (2, 30.2)):
        info = ffprobe(h.cwd / f"talk-clip-{n}.mp4")
        assert (info["video"], info["audio"], info["size"]) == ("h264", "aac", (1080, 1920))
        assert abs(info["duration"] - expected) <= 0.3, info
    assert h.files() == ["talk-clip-1.mp4", "talk-clip-2.mp4", "talk-clips.md"]


def make_source(path, size, rotation=None):
    """A 40 s video of `size` with a tone; `rotation` degrees is carried as a display matrix."""
    plain = path if rotation is None else path.with_name("plain-" + path.name)
    ff("-f", "lavfi", "-i", f"testsrc=size={size}:rate=10:duration=40", "-f", "lavfi", "-i", "sine=duration=40",
       "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", str(plain))
    if rotation is not None:
        ff("-display_rotation", str(rotation), "-i", str(plain), "-c", "copy", str(path))


@pytest.mark.parametrize(("size", "rotation"), [("144x320", None), ("160x360", None), ("320x180", None),
                                                ("360x160", 90)])
def test_any_source_shape_becomes_a_1080x1920_clip(host, tmp_path, size, rotation):
    # Bug caught: a source narrower than 9:16 failing in pad, or a rotated phone video cropped as if it were wide.
    src = tmp_path / "src.mp4"
    make_source(src, size, rotation)
    h = host(segments=((0.0, 30.0, "a"), (30.0, 40.0, "b")), reply=reply_with((1, 1, "A")))
    seed(h, src, "talk.mp4")
    answer = h.run({"video": "talk.mp4", "count": 1, **PLAIN})
    assert answer["result"]["exit_code"] == 0, h.said()
    assert ffprobe(h.cwd / "talk-clip-1.mp4")["size"] == (1080, 1920)


def test_a_taken_name_moves_the_whole_set_to_the_next_base(host, wide):
    # Bug caught: clip 2 of a set overwriting or skipping a taken name, so a set mixes two bases.
    h = host(segments=SPEECH[:3], reply=reply_with((1, 1, "A"), (3, 3, "C")))
    seed(h, wide)
    (h.cwd / "talk-clip-2.mp4").write_text("mine")
    h.run({"video": "talk.mp4", "count": 2, **PLAIN})
    assert h.files() == ["talk-2-clip-1.mp4", "talk-2-clip-2.mp4", "talk-2-clips.md", "talk-clip-2.mp4"]
    assert (h.cwd / "talk-clip-2.mp4").read_text().strip() == "mine"
    assert "`talk-2-clip-2.mp4`" in (h.cwd / "talk-2-clips.md").read_text()


def test_a_name_taken_during_the_run_fails_that_clip_and_reports_it(host, wide, tmp_path):
    # Bug caught: a clip taken meanwhile being replaced, or the run claiming success.
    h = host(segments=SPEECH[:3], reply=reply_with((1, 1, "A"), (3, 3, "C")))
    seed(h, wide)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "ffmpeg"
    fake.write_text(f'#!/bin/sh\ncase " $* " in *" -vf "*) echo mine > "{h.cwd}/talk-clip-1.mp4";; esac\nexec {shutil.which("ffmpeg")} "$@"\n')
    fake.chmod(0o755)
    h.env["PATH"] = f"{bin_dir}:{os.environ['PATH']}"
    h.run({"video": "talk.mp4", "count": 1, **PLAIN})
    assert "talk-clip-1.mp4 already exists" in h.said()
    assert (h.cwd / "talk-clip-1.mp4").read_text().strip() == "mine"
    assert not [f for f in h.files() if f.endswith(".part")]


def test_cancel_during_clip_2_keeps_clip_1_and_cleans_up(host, wide, tmp_path):
    # Bug caught: a cancel losing finished clips, or leaving a .part file, a temp dir or notes naming clip 2.
    h = host(segments=SPEECH[:3], reply=reply_with((1, 1, "A"), (2, 2, "B")))
    seed(h, wide)
    bin_dir, mark = tmp_path / "bin", tmp_path / "mark"
    bin_dir.mkdir()
    fake = bin_dir / "ffmpeg"
    fake.write_text(f'#!/bin/sh\nfor last; do :; done\ncase " $* " in *" -vf "*)\n'
                    f'  if [ -e {mark} ]; then touch "$last"; exec sleep 30; fi; touch {mark};;\nesac\n'
                    f'exec {shutil.which("ffmpeg")} "$@"\n')
    fake.chmod(0o755)
    h.env["PATH"] = f"{bin_dir}:{os.environ['PATH']}"
    result = []
    t = threading.Thread(target=lambda: result.append(h.run({"video": "talk.mp4", "count": 2, **PLAIN})))
    t.start()
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline and not (h.cwd / "talk-clip-1.mp4").exists():
        time.sleep(0.1)
    while time.monotonic() < deadline and not [f for f in os.listdir(h.cwd) if f.endswith(".part")]:
        time.sleep(0.1)
    h.send(method="cancel", params={})
    t.join(60)
    assert result and result[0]["error"]["code"] == -32800, result
    assert h.files() == ["talk-clip-1.mp4", "talk-clips.md"]
    notes = (h.cwd / "talk-clips.md").read_text()
    assert "talk-clip-1.mp4" in notes and "clip-2" not in notes
    assert not [d for d in os.listdir(h.tmp) if d.startswith("dock-clip-")]
    assert "talk-clip-1.mp4" in " ".join(h.logs())


@pytest.fixture(scope="session")
def blue(tmp_path_factory):
    """A 40 s plain blue 16:9 video with a tone: any difference between two frames is caption ink."""
    path = tmp_path_factory.mktemp("blue") / "blue.mp4"
    ff("-f", "lavfi", "-i", "color=c=blue:s=320x180:r=10:d=40", "-f", "lavfi", "-i", "sine=duration=40",
       "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", str(path))
    return path


def frame(host, source, text, captions=True):
    """The gray pixels of the frame at 1 s of the clip made from one 30 s line saying `text`."""
    h = host(segments=((0.0, 30.0, text), (30.0, 40.0, "tail")), reply=reply_with((1, 1, "A")))
    seed(h, source)
    assert h.run({"video": "talk.mp4", "count": 1, "no_captions": not captions})["result"]["exit_code"] == 0, h.said()
    out = subprocess.run(["ffmpeg", "-v", "error", "-ss", "1", "-i", str(h.cwd / "talk-clip-1.mp4"), "-frames:v", "1",
                          "-f", "rawvideo", "-pix_fmt", "gray", "-"], capture_output=True, check=True).stdout
    for f in h.cwd.iterdir():  # the next call of the test runs in the same folder and must get the same names
        f.unlink()
    return out


@needs_libass
def test_a_caption_is_drawn_in_the_lower_third(host, blue):
    # Bug caught: captions not burned in, or drawn at the top or middle of the vertical frame.
    plain, captioned = frame(host, blue, "HELLO WORLD", False), frame(host, blue, "HELLO WORLD")
    assert plain != captioned
    width, height = 1080, 1920
    rows = [y for y in range(height) if captioned[y * width:(y + 1) * width] != plain[y * width:(y + 1) * width]]
    assert rows and rows[0] > height * 2 / 3 and rows[-1] < height, (rows[:1], rows[-1:])


@needs_libass
def test_formatting_codes_in_caption_text_are_not_drawn(host, blue):
    # Bug caught: {\fs200} or tags in the transcript resizing, moving or literally appearing in the caption.
    plain = frame(host, blue, "hi")
    assert plain != frame(host, blue, "hi", False)  # the caption is there to compare
    assert frame(host, blue, "{\\fs200}{\\pos(0,0)}<b>hi</b>") == plain


def fake_ffmpeg(h, tmp_path, listing, log=None):
    """Puts an ffmpeg on the plugin's PATH whose `-filters` prints `listing`; every other call is logged to `log` (if
    given) and handed to the real ffmpeg."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "ffmpeg"
    note = f'echo "$@" >> "{log}"\n' if log else ""
    fake.write_text(f'#!/bin/sh\ncase " $* " in *" -filters "*) echo "{listing}"; exit 0;; esac\n{note}'
                    f'exec {shutil.which("ffmpeg")} "$@"\n')
    fake.chmod(0o755)
    h.env["PATH"] = f"{bin_dir}:{os.environ['PATH']}"


def test_captions_without_libass_fail_before_whisper_or_the_model(host, tmp_path):
    # Bug caught: a missing subtitles filter found only after transcribing, picking and the first cut attempt.
    h = host(segments=SPEECH)
    make_video(h.inn / "talk.mp4", 120)
    fake_ffmpeg(h, tmp_path, " T.. scale  V->V")
    h.run({"video": "talk.mp4"})
    assert "this ffmpeg has no libass (needed for captions); use --no-captions" in h.said()
    assert untouched(h)


def test_a_clip_whose_captions_are_all_empty_is_cut_without_the_subtitles_filter(host, tmp_path):
    # Bug caught: an empty SRT handed to the subtitles filter, which can fail or draw nothing after an extra pass.
    h = host(segments=((0.0, 30.0, "{\\an8}"), (30.0, 40.0, "tail")), reply=reply_with((1, 1, "A")))
    make_video(h.inn / "talk.mp4", 40)
    log = tmp_path / "ffmpeg.log"
    fake_ffmpeg(h, tmp_path, " T.. subtitles  V->V", log)
    assert h.run({"video": "talk.mp4", "count": 1})["result"]["exit_code"] == 0, h.said()
    cut = [line for line in log.read_text().splitlines() if " -vf " in line]
    assert len(cut) == 1 and "subtitles" not in cut[0]


def test_a_failing_notes_write_after_a_failed_clip_does_not_hide_the_clips_error(host, wide, tmp_path):
    # Bug caught: the cleanup's own error replacing the original one (cancel or failure) it was cleaning up after.
    h = host(segments=SPEECH[:3], reply=reply_with((1, 1, "A"), (2, 2, "B")))
    seed(h, wide)
    bin_dir, mark = tmp_path / "bin", tmp_path / "mark"
    bin_dir.mkdir()
    fake = bin_dir / "ffmpeg"
    fake.write_text(f'#!/bin/sh\ncase " $* " in *" -vf "*)\n'
                    f'  if [ -e {mark} ]; then mkdir "{h.cwd}/talk-clips.md"; echo "boom" >&2; exit 1; fi; touch {mark};;\n'
                    f'esac\nexec {shutil.which("ffmpeg")} "$@"\n')
    fake.chmod(0o755)
    h.env["PATH"] = f"{bin_dir}:{os.environ['PATH']}"
    h.run({"video": "talk.mp4", "count": 2, **PLAIN})
    assert "boom" in h.said() and "already exists" not in h.said()
    assert "could not write the notes" in " ".join(h.logs("warn"))
