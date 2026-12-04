"""The music mix with real ffmpeg: a fake narrate server, a script (no model call), ffprobe."""

import json
import shutil
import subprocess

import pytest
from conftest import RATE
from test_music import make_wav
from test_podcast import SCRIPT

from commands import run as podcast
from plugkit import cancel
from plugkit.rpc import Context

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
                                reason="needs ffmpeg and ffprobe")


def probe(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-of", "json", "-show_streams", "-show_format", str(path)],
                         capture_output=True, text=True, check=True).stdout
    return json.loads(out)


def test_music_gives_intro_voices_outro_in_one_audio_stream(tmp_path, monkeypatch, narrate_server):
    # catches: a wrong total length (looped music running on, no intro or outro), a second stream, a bad result
    cwd, inn = tmp_path / "out", tmp_path / "in"
    cwd.mkdir()
    inn.mkdir()
    server = narrate_server(seconds=[1.0, 2.0, 0.5])
    monkeypatch.setenv("DOCK_NARRATE_URL", server.url)
    make_wav(inn / "m.wav", channels=2, frames=44100 * 3, rate=44100)
    (inn / "talk.podcast.md").write_text(SCRIPT)
    result = podcast.run({"from_script": "talk.podcast.md", "music": "m.wav"},
                         Context(str(cwd), str(inn), None, cancel.Call()))
    voices = 3.5 + 2 * podcast.PAUSE
    info = probe(cwd / "talk.podcast.wav")
    assert sorted(p.name for p in cwd.iterdir()) == ["talk.podcast.wav"]
    assert [s["codec_type"] for s in info["streams"]] == ["audio"]
    assert abs(float(info["format"]["duration"]) - (5 + voices + 4)) <= 0.1
    assert abs(result["seconds"] - (5 + voices + 4)) <= 0.1
    assert RATE == 24000
