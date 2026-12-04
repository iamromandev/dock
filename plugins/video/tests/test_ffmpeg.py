"""The whole pipeline with real ffmpeg on small inputs (AC1, NFR4): fake servers, a 320x180 test size, ffprobe."""

import json
import shutil
import subprocess
import time

import pytest
from conftest import ImageServer, NarrateServer

from commands import run as video
from plugkit import cancel
from plugkit.rpc import Context

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
                                reason="needs ffmpeg and ffprobe")


def probe(path, *args):
    out = subprocess.run(["ffprobe", "-v", "error", "-of", "json", *args, str(path)],
                         capture_output=True, text=True, check=True).stdout
    return json.loads(out)


def test_three_scenes_make_an_mp4_with_the_planned_streams_timing_and_cues(tmp_path, monkeypatch, servers):
    # catches: wrong codecs/size/fps, picture times off the clip lengths, lost last picture, wrong cue times, no faststart
    cwd, inn = tmp_path / "out", tmp_path / "in"
    cwd.mkdir()
    inn.mkdir()
    image = servers(ImageServer)
    narrate = servers(NarrateServer, seconds=[1.0, 2.0, 0.5])
    monkeypatch.setenv("DOCK_IMAGE_URL", image.url)
    monkeypatch.setenv("DOCK_NARRATE_URL", narrate.url)
    monkeypatch.setattr(video, "SIZES", {"320x180": (320, 180)})
    story = {"version": 1, "source": "f.md",
             "scenes": [{"narration": n, "image_prompt": f"p{i}"} for i, n in enumerate(["It's 5: 100% sure.", "Two.", "Three."])]}
    (inn / "f.scenes.json").write_text(json.dumps(story))
    started = time.monotonic()
    result = video.run({"file": "f.scenes.json", "size": "320x180"}, Context(str(cwd), str(inn), None, cancel.Call()))
    assert time.monotonic() - started < 60
    assert result["scenes"] == 3
    out = cwd / "f.mp4"
    assert sorted(p.name for p in cwd.iterdir()) == ["f.mp4"]
    info = probe(out, "-show_streams", "-show_format")
    kinds = {s["codec_type"]: s for s in info["streams"]}
    assert (kinds["video"]["codec_name"], kinds["video"]["pix_fmt"]) == ("h264", "yuv420p")
    assert (kinds["video"]["width"], kinds["video"]["height"]) == (320, 180)
    assert kinds["video"]["r_frame_rate"] == "30/1"
    assert kinds["audio"]["codec_name"] == "aac"
    assert kinds["subtitle"]["codec_name"] == "mov_text"
    assert abs(float(kinds["video"]["duration"]) - 3.5) <= 1 / 30 + 0.1
    assert abs(float(info["format"]["duration"]) - 3.5) <= 1 / 30 + 0.1
    packets = probe(out, "-select_streams", "s", "-show_packets")["packets"]
    assert [round(float(p["pts_time"]), 1) for p in packets if int(p["size"]) > 2] == [0.0, 1.0, 3.0]
    data = out.read_bytes()
    assert data.index(b"moov") < data.index(b"mdat")


def test_portrait_size_is_rounded_up_for_the_server_then_cropped_horizontally(tmp_path, monkeypatch, servers):
    # catches: a portrait frame that is the wrong size (256 wide) or squashed, or a wrong duration
    cwd, inn = tmp_path / "out", tmp_path / "in"
    cwd.mkdir()
    inn.mkdir()
    image = servers(ImageServer)
    narrate = servers(NarrateServer, seconds=[1.0])
    monkeypatch.setenv("DOCK_IMAGE_URL", image.url)
    monkeypatch.setenv("DOCK_NARRATE_URL", narrate.url)
    monkeypatch.setattr(video, "SIZES", {"180x320": (180, 320)})
    story = {"version": 1, "source": "f.md", "scenes": [{"narration": "One.", "image_prompt": "p"}]}
    (inn / "f.scenes.json").write_text(json.dumps(story))
    video.run({"file": "f.scenes.json", "size": "180x320", "quality": "full"}, Context(str(cwd), str(inn), None, cancel.Call()))
    assert (image.requests[0]["body"]["width"], image.requests[0]["body"]["height"]) == (256, 320)
    info = probe(cwd / "f.mp4", "-show_streams", "-show_format")
    kinds = {s["codec_type"]: s for s in info["streams"]}
    assert (kinds["video"]["width"], kinds["video"]["height"]) == (180, 320)
    assert abs(float(info["format"]["duration"]) - 1.0) <= 0.15


def test_subtitle_text_survives_into_mov_text_as_written(tmp_path, monkeypatch, servers):
    # catches: <b>, {\an8} and backslash codes in narration being interpreted by ffmpeg instead of shown
    cwd, inn = tmp_path / "out", tmp_path / "in"
    cwd.mkdir()
    inn.mkdir()
    monkeypatch.setenv("DOCK_IMAGE_URL", servers(ImageServer).url)
    monkeypatch.setenv("DOCK_NARRATE_URL", servers(NarrateServer, seconds=[1.0]).url)
    monkeypatch.setattr(video, "SIZES", {"320x180": (320, 180)})
    text = "<b>bold</b> {\\an8} a\\Nb &lt; x"
    story = {"version": 1, "source": "f.md", "scenes": [{"narration": text, "image_prompt": "p"}]}
    (inn / "f.scenes.json").write_text(json.dumps(story))
    video.run({"file": "f.scenes.json", "size": "320x180"}, Context(str(cwd), str(inn), None, cancel.Call()))
    raw = tmp_path / "subs.bin"
    subprocess.run(["ffmpeg", "-v", "error", "-i", str(cwd / "f.mp4"), "-map", "0:s", "-c:s", "copy", "-f", "data", str(raw)],
                   check=True)
    data = raw.read_bytes()
    length = int.from_bytes(data[:2], "big")
    shown = data[2:2 + length].decode()
    assert shown == "\u2039b>bold\u2039/b> \u2774\u29f5an8} a\u29f5Nb &lt; x"
    assert b"styl" not in data


@pytest.mark.parametrize(("channels", "rate", "width"), [(2, 44100, 2), (1, 8000, 1), (2, 44100, 3)])
def test_music_is_mixed_under_the_narration_without_changing_the_length(tmp_path, monkeypatch, servers, channels, rate, width):
    # catches: the looped music making the video longer, a second audio stream, or a music format ffmpeg cannot mix
    from test_music import make_wav

    cwd, inn = tmp_path / "out", tmp_path / "in"
    cwd.mkdir()
    inn.mkdir()
    monkeypatch.setenv("DOCK_IMAGE_URL", servers(ImageServer).url)
    monkeypatch.setenv("DOCK_NARRATE_URL", servers(NarrateServer, seconds=[4.0]).url)
    monkeypatch.setattr(video, "SIZES", {"320x180": (320, 180)})
    make_wav(inn / "m.wav", channels=channels, frames=rate * 3, rate=rate, width=width)
    story = {"version": 1, "source": "f.md", "scenes": [{"narration": "One.", "image_prompt": "p"}]}
    (inn / "f.scenes.json").write_text(json.dumps(story))
    video.run({"file": "f.scenes.json", "size": "320x180", "music": "m.wav"}, Context(str(cwd), str(inn), None, cancel.Call()))
    info = probe(cwd / "f.mp4", "-show_streams", "-show_format")
    assert [s["codec_type"] for s in info["streams"]].count("audio") == 1
    assert abs(float(info["format"]["duration"]) - 4.0) <= 0.1
