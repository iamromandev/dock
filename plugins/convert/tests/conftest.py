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


@pytest.fixture(scope="session")
def media(tmp_path_factory):
    """The in folder: fixture files made once per session."""
    if not HAVE_FFMPEG:
        pytest.skip("ffmpeg and ffprobe are not on PATH")
    d = tmp_path_factory.mktemp("media")
    sine = ["-f", "lavfi", "-i", "sine=frequency=440:duration={}"]
    ff("-f", "lavfi", "-i", "testsrc=size=1920x1080:rate=25:duration=10", *[s.format(10) for s in sine], "-c:v", "libx264",
       "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(d / "clip.mp4"))
    ff("-f", "lavfi", "-i", "testsrc=size=854x480:rate=25:duration=3", *[s.format(3) for s in sine], "-c:v", "libx264",
       "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(d / "small.mp4"))
    ff("-f", "lavfi", "-i", "testsrc=size=320x240:rate=25:duration=2", "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p",
       str(d / "silent.mp4"))
    ff(*[s.format(10) for s in sine], "-c:a", "libmp3lame", str(d / "tone.mp3"))
    ff("-f", "lavfi", "-i", "testsrc=size=300x300:rate=1", "-frames:v", "1", str(d / "cover.png"))
    ff("-i", str(d / "tone.mp3"), "-i", str(d / "cover.png"), "-map", "0", "-map", "1", "-c", "copy", "-id3v2_version", "3",
       "-disposition:v:0", "attached_pic", str(d / "cover.mp3"))
    ff(*[s.format(3) for s in sine], "-c:a", "libmp3lame", str(d / "other.ts.mp3"))
    ff("-i", str(d / "other.ts.mp3"), "-c", "copy", "-f", "mpegts", str(d / "other.ts"))
    ff("-f", "lavfi", "-i", "testsrc=size=641x481:rate=25:duration=1", "-an", "-c:v", "ffv1", str(d / "odd.mkv"))
    ff("-f", "lavfi", "-i", "sine=frequency=440:duration=2", "-ac", "6", str(d / "six.wav"))
    (d / "x%03d.jpg").write_bytes(b"x")
    (d / "text.mp4").write_text("this is not a video\n")
    (d / "empty.mp4").write_bytes(b"")
    (d / "truncated.mp4").write_bytes((d / "clip.mp4").read_bytes()[:60_000])
    (d / "url.m3u8").write_text("#EXTM3U\n#EXT-X-TARGETDURATION:5\n#EXTINF:5,\nhttp://127.0.0.1:9/seg.ts\n#EXT-X-ENDLIST\n")
    (d / "local.m3u8").write_text("#EXTM3U\n#EXT-X-TARGETDURATION:5\n#EXTINF:3,\nother.ts\n#EXT-X-ENDLIST\n")
    (d / "concat.ffconcat").write_text(f"ffconcat version 1.0\nfile '{d / 'clip.mp4'}'\n")
    (d / "my clip é ü.mp4").write_bytes((d / "small.mp4").read_bytes())
    return d


def ffprobe(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
                         check=True, capture_output=True, text=True).stdout
    info = json.loads(out)
    video = [s for s in info["streams"] if s["codec_type"] == "video" and not s.get("disposition", {}).get("attached_pic")]
    audio = [s for s in info["streams"] if s["codec_type"] == "audio"]
    return {"channels": audio[0]["channels"] if audio else 0, "width": video[0]["width"] if video else None, "duration": float(info["format"]["duration"]), "has_video": bool(video),
            "has_audio": any(s["codec_type"] == "audio" for s in info["streams"]),
            "height": video[0]["height"] if video else None, "format": info["format"]["format_name"]}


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
        self.send(id=2, method="invoke", params={"command": "convert", "inputs": inputs, "cwd": str(out_dir), "in_dir": str(in_dir)})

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


class Converter:
    """convert(inputs, env=None, in_dir=media, out_dir=out) -> Result. The out folder is tmp_path/out."""

    def __init__(self, media, out):
        self.media, self.out = media, out

    def __call__(self, inputs, env=None, in_dir=None, out_dir=None):
        return Session(inputs, in_dir or self.media, out_dir or self.out, env).finish()

    def start(self, inputs, env=None):
        return Session(inputs, self.media, self.out, env)


@pytest.fixture
def convert(media, tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    return Converter(media, out)
