"""What only the real ffmpeg can show, fed with a generated tone. Skipped where there is no ffmpeg."""

import json
import os
import random
import shutil
import signal
import subprocess
import time

import pytest

import rig
from audio import Store
from errors import Refusal
from recorder import Recorder
from rig import BUILT_IN, until

pytestmark = pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="needs ffmpeg")
TONE = "sine=frequency=440:sample_rate=48000"


@pytest.fixture
def real(tmp_path):
    return rig.Real(tmp_path / "real")


@pytest.fixture
def record(real, data):
    """A recorder that hears `source`; no ffmpeg is left when the test is over."""
    made = []

    def record(source=TONE, programs=None) -> Recorder:
        programs = programs or real.programs(source)
        made.append(Recorder(Store(data, programs), programs, time.monotonic))
        return made[-1]

    yield record
    for r in made:
        r.close()
    assert [p for p in map(int, real.pids.read_text().split()) if rig.running(p)] == []


def look(path) -> dict:
    """The one stream of a file, after decoding all of it without an error."""
    checked = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-f", "null", "-"], capture_output=True, text=True)
    assert (checked.returncode, checked.stderr) == (0, "")
    shown = subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-of", "json", path], capture_output=True)
    (stream,) = json.loads(shown.stdout)["streams"]
    return stream


def test_a_recording_that_reaches_its_limit_is_one_mono_file(record, data):
    r = record()
    name = r.start(BUILT_IN, 2)["recording"]
    assert until(lambda: r.state(name)["ended"]) == "limit"
    done = r.stop(name)
    assert done["seconds"] == pytest.approx(2, abs=0.2)
    stream = look(data / "audio" / done["file"])
    assert (stream["codec_name"], stream["channels"]) == ("aac", 1)


def test_a_minute_of_sound_takes_at_most_670_kb(record, data, real):
    noise = "anoisesrc=sample_rate=48000:amplitude=0.5"  # harder to make small than speech
    programs = rig.Programs(path=str(real.folder), source=lambda index: ["-f", "lavfi", "-i", noise])  # not in real time
    r = record(programs=programs)
    name = r.start(BUILT_IN, 60)["recording"]
    assert until(lambda: r.state(name)["ended"]) == "limit"
    done = r.stop(name)
    assert done["seconds"] == pytest.approx(60, abs=0.2)
    assert (data / "audio" / done["file"]).stat().st_size <= 670_000


@pytest.mark.parametrize(("source", "ended"), [
    ("anullsrc=sample_rate=48000", "silent"),
    ("anoisesrc=sample_rate=48000:amplitude=0.0003", None),
    ("sine=sample_rate=16000", None),
], ids=["digital silence", "faint noise", "a 16 kHz headset"])
def test_silence_is_told_from_a_quiet_room_within_five_seconds(record, data, source, ended):
    r = record(source)
    begun = time.monotonic()
    name = r.start(BUILT_IN, 60)["recording"]
    state = until(lambda: (s := r.state(name)) and (s["ended"] or s["seconds"] >= 3) and s)
    assert state["ended"] == ended
    if ended:
        until(lambda: r.busy() is None)
        assert list((data / "audio").iterdir()) == []
    assert time.monotonic() - begun < 5


def test_leaving_switches_the_recorder_off_at_once_and_keeps_all_of_the_sound(record, data):
    r = record()
    name = r.start(BUILT_IN, 60)["recording"]
    heard = until(lambda: (s := r.state(name)["seconds"]) >= 2 and s)
    assert (r.leave(name), r.busy()) == ({"kept": True}, None)
    done = r.pack(name)
    assert done["ended"] == "interrupted"
    assert heard <= done["seconds"] <= heard + 2  # killed, it would lose the last second
    look(data / "audio" / done["file"])


def test_a_recorder_killed_at_a_random_moment_loses_at_most_five_seconds(record, data, real):
    r = record()
    begun = time.monotonic()
    name = r.start(BUILT_IN, 60)["recording"]
    until(lambda: r.state(name)["seconds"] >= 2)
    moment = random.uniform(0, 1.5)
    waiting = time.monotonic()
    until(lambda: r.state(name) and time.monotonic() - waiting >= moment)
    os.kill(real.pid(), signal.SIGKILL)
    passed = time.monotonic() - begun
    until(lambda: r.busy() is None)  # a stop before the helper noticed would count as the user's
    done = r.stop(name)
    assert done["ended"] == "lost"
    assert done["seconds"] >= 1 and passed - done["seconds"] <= 5, moment
    look(data / "audio" / done["file"])


def test_a_helper_killed_while_the_sound_is_stalled_leaves_nothing_running(real, data, tmp_path):
    fifo = tmp_path / "samples"
    os.mkfifo(fifo)
    with rig.Helper(data, "tone.py", real.folder, "--samples", str(fifo)) as helper, open(fifo, "r+b", buffering=0) as f:
        name = helper.ask("/start", {"mic": BUILT_IN, "seconds": 60})[1]["recording"]
        sound = memoryview(random.Random(1).randbytes(5 * 48000 * 2))
        while sound:
            sound = sound[f.write(sound):]
        until(lambda: helper.ask("/state", {"recording": name})[1]["seconds"] >= 4)
        shown = subprocess.run(["pgrep", "-P", str(helper.process.pid)], capture_output=True, text=True).stdout
        children = [int(pid) for pid in shown.split()]
        assert real.pid() in children
        try:
            assert len(children) == 3  # ffmpeg, its guard, and what keeps the Mac awake
        finally:
            helper.process.kill()
            try:
                until(lambda: not any(map(rig.running, children)), timeout=5)
            finally:
                for pid in filter(rig.running, children):
                    os.kill(pid, signal.SIGKILL)


def test_pieces_that_are_really_a_playlist_pull_in_no_other_file(real, data):
    store = Store(data, real.programs(TONE))
    name, file = store.create()
    os.write(file, b"ffconcat version 1.0\nfile secret.m4a\n")
    os.close(file)
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", TONE, "-t", "2", str(store.folder / "secret.m4a")],
                   check=True)
    assert store.kept()[0]["seconds"] == 0
    with pytest.raises(Refusal):
        store.pack(name)
    assert not (store.folder / f"{name}.m4a").exists()


def test_a_killed_helper_takes_ffmpeg_with_it_and_the_next_one_finds_the_audio(real, data):
    with rig.Helper(data, "tone.py", real.folder) as first:
        name = first.ask("/start", {"mic": BUILT_IN, "seconds": 60})[1]["recording"]
        until(lambda: first.ask("/state", {"recording": name})[1]["seconds"] >= 3)
        pid = real.pid()
        assert rig.running(pid)
        first.process.kill()
        until(lambda: not rig.running(pid), timeout=5)
    with rig.Helper(data, "tone.py", real.folder) as second:
        (kept,) = second.ask("/kept", {})[1]["kept"]
        assert (kept["recording"], kept["seconds"] >= 1) == (name, True)
        status, done = second.ask("/pack", {"recording": name})
        assert (status, done["ended"]) == (200, "interrupted")
        look(data / "audio" / done["file"])
        assert second.ask("/forget", {"recording": name}) == (200, {})
    assert list((data / "audio").iterdir()) == []
