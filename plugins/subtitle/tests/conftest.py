"""Fixtures made with the host's real ffmpeg, and a driver that runs main.py over stdio (no Docker)."""

import json
import os
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import pytest

MAIN = Path(__file__).resolve().parent.parent / "src" / "main.py"
HAVE_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None
needs_ffmpeg = pytest.mark.skipif(not HAVE_FFMPEG, reason="ffmpeg and ffprobe are not on PATH")


def has_encoder(name):
    if not HAVE_FFMPEG:
        return False
    out = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"], capture_output=True, text=True).stdout
    return f" {name} " in out


def ff(*args):
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", *args], check=True, stdin=subprocess.DEVNULL)


def has_libass():
    if not HAVE_FFMPEG:
        return False
    out = subprocess.run(["ffmpeg", "-hide_banner", "-filters"], capture_output=True, text=True).stdout
    return " subtitles " in out


needs_libass = pytest.mark.skipif(not has_libass(), reason="this ffmpeg has no libass (no subtitles filter)")


@pytest.fixture(scope="session", autouse=True)
def libass_required():
    """SUBTITLE_REQUIRE_LIBASS=1 (the Docker run) turns a missing libass into a failure, so no burn test can skip silently."""
    if os.environ.get("SUBTITLE_REQUIRE_LIBASS") == "1" and not has_libass():
        pytest.fail("SUBTITLE_REQUIRE_LIBASS=1 but this ffmpeg has no libass", pytrace=False)

SRT = "1\n00:00:00,200 --> 00:00:00,900\nHello there\n\n2\n00:00:01,000 --> 00:00:01,500\nBye\n"
VTT = "WEBVTT\n\n00:00.200 --> 00:00.900\n<c.yellow>Hello</c> <b>there</b>\n"


@pytest.fixture(scope="session")
def media(tmp_path_factory):
    """The in folder: tiny fixture files (1 s) made once per session."""
    if not HAVE_FFMPEG:
        pytest.skip("ffmpeg and ffprobe are not on PATH")
    d = tmp_path_factory.mktemp("media")
    video = ["-f", "lavfi", "-i", "testsrc=size=320x240:rate=25:duration=1"]
    sine = ["-f", "lavfi", "-i", "sine=frequency=440:duration=1"]
    ff(*video, *sine, "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(d / "vid.mp4"))
    ff("-i", str(d / "vid.mp4"), "-c", "copy", str(d / "vid.mov"))
    ff("-i", str(d / "vid.mp4"), "-c", "copy", str(d / "vid.mkv"))
    ff("-i", str(d / "vid.mp4"), "-vn", "-c", "copy", str(d / "audio.mp4"))
    if has_encoder("libvpx-vp9") and has_encoder("libopus"):
        ff(*video, *sine, "-c:v", "libvpx-vp9", "-deadline", "realtime", "-c:a", "libopus", "-shortest", str(d / "vid.webm"))
    (d / "old.srt").write_text("1\n00:00:00,100 --> 00:00:00,500\nold\n")
    ff("-i", str(d / "vid.mp4"), "-i", str(d / "old.srt"), "-map", "0", "-map", "1", "-c", "copy", "-c:s", "srt",
       "-metadata:s:s:0", "language=deu", str(d / "withsub.mkv"))
    ff("-i", str(d / "vid.mp4"), "-i", str(d / "old.srt"), "-map", "0", "-map", "1", "-c", "copy", "-c:s", "mov_text",
       str(d / "withsub.mp4"))
    if (d / "vid.webm").exists():
        (d / "old.vtt").write_text("WEBVTT\n\n00:00.100 --> 00:00.500\nold\n")
        ff("-i", str(d / "vid.webm"), "-i", str(d / "old.vtt"), "-map", "0", "-map", "1", "-c", "copy", "-c:s", "webvtt",
           str(d / "withsub.webm"))
    (d / "font.bin").write_bytes(b"not really a font")
    ff("-i", str(d / "vid.mp4"), "-c", "copy", "-attach", str(d / "font.bin"), "-metadata:s:t", "mimetype=application/x-truetype-font",
       "-metadata:s:t", "filename=font.ttf", str(d / "attached.mkv"))
    ff("-f", "lavfi", "-i", "color=c=red:s=64x64", "-frames:v", "1", str(d / "cover.jpg"))
    ff("-i", str(d / "vid.mp4"), "-i", str(d / "cover.jpg"), "-map", "0:a", "-map", "1", "-map", "0:v", "-c", "copy",
       "-disposition:1", "attached_pic", str(d / "audiofirst.mp4"))  # audio is stream 0, the cover 2, the real video 1
    (d / "a.srt").write_text(SRT)
    (d / "a'b:c,[d].srt").write_text(SRT)
    (d / "a.vtt").write_text(VTT)
    (d / "big.srt").write_bytes(b"x" * 5_000_001)
    (d / "empty.srt").write_text("nothing here\n")
    (d / "text.mp4").write_text("this is not a video\n")
    return d


def ffprobe(path):
    """The codec names by stream type, the container's format name and the subtitle languages."""
    out = subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
                         check=True, capture_output=True, text=True).stdout
    info = json.loads(out)
    streams = info["streams"]
    return {"video": [s["codec_name"] for s in streams if s["codec_type"] == "video"],
            "audio": [s["codec_name"] for s in streams if s["codec_type"] == "audio"],
            "subs": [s["codec_name"] for s in streams if s["codec_type"] == "subtitle"],
            "langs": [s.get("tags", {}).get("language") for s in streams if s["codec_type"] == "subtitle"],
            "attachments": [s.get("tags", {}).get("filename") for s in streams if s["codec_type"] == "attachment"],
            "format": info["format"]["format_name"]}


@dataclass
class Result:
    answer: dict
    bars: list = field(default_factory=list)
    logs: list = field(default_factory=list)
    seconds: float = 0.0

    @property
    def code(self):
        return self.answer.get("result", {}).get("exit_code")

    @property
    def error_code(self):
        return self.answer.get("error", {}).get("code")

    @property
    def outputs(self):
        return self.answer.get("result", {}).get("outputs")

    def said(self, level=None):
        return [m for lv, m in self.logs if level in (None, lv)]


class Session:
    """One main.py process: start an invoke, optionally cancel it, then read the answer."""

    def __init__(self, inputs, in_dir, out_dir, env=None):
        full_env = {**os.environ, **(env or {})}
        self.p = subprocess.Popen([sys.executable, str(MAIN)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                                  env=full_env, cwd=str(out_dir))
        self.started = time.monotonic()
        self.lines = []
        self.timer = threading.Timer(60, self.p.kill)
        self.timer.start()
        self.send(id=1, method="initialize", params={})
        self.send(id=2, method="invoke", params={"command": "subtitle", "inputs": inputs, "cwd": str(out_dir), "in_dir": str(in_dir)})

    def send(self, **msg):
        assert self.p.stdin
        self.p.stdin.write(json.dumps({"jsonrpc": "2.0", **msg}) + "\n")
        self.p.stdin.flush()

    def wait_for_bar(self):
        assert self.p.stdout
        while True:
            line = self.p.stdout.readline()
            assert line, "plugin ended before a bar"
            self.lines.append(json.loads(line))
            if self.lines[-1].get("method") == "bar":
                return

    def finish(self):
        assert self.p.stdout
        self.send(id=3, method="shutdown", params={})
        for line in self.p.stdout:
            self.lines.append(json.loads(line))
        self.p.wait()
        self.timer.cancel()
        by_id = {m.get("id"): m for m in self.lines if "id" in m and "method" not in m}
        notes = [m for m in self.lines if "method" in m]
        return Result(by_id[2], [m["params"] for m in notes if m["method"] == "bar"],
                      [(m["params"]["level"], m["params"]["message"]) for m in notes if m["method"] == "log"],
                      time.monotonic() - self.started)


class Runner:
    """subtitle(inputs, env=None, in_dir=media, out_dir=out) -> Result. The out folder is tmp_path/out."""

    def __init__(self, media, out):
        self.media, self.out = media, out

    def __call__(self, inputs, env=None, in_dir=None, out_dir=None):
        return Session(inputs, in_dir or self.media, out_dir or self.out, env).finish()

    def start(self, inputs, env=None):
        return Session(inputs, self.media, self.out, env)


@pytest.fixture
def subtitle(media, tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    return Runner(media, out)
