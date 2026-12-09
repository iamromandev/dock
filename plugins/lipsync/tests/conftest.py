"""Helpers: real ffmpeg clips, a stand-in lipsync server and a driver that runs main.py over stdio like the dock host."""

import io
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from PIL import Image

MAIN = Path(__file__).resolve().parent.parent / "src" / "main.py"
HAVE_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None
needs_ffmpeg = pytest.mark.skipif(not HAVE_FFMPEG, reason="ffmpeg and ffprobe are not on PATH")
FACE = (8, 6, 24, 18)  # the box the stand-in server paints (x1, y1, x2, y2)


def ff(*args):
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", *args], check=True, stdin=subprocess.DEVNULL)


def make_video(path, seconds=2.0, rate=25, size="64x48", audio=False, extra=(), source=None):
    """`seconds` of a moving test pattern; the codecs follow the extension (webm: VP9 and Opus), `extra` goes before the
    output. `source` replaces the lavfi input."""
    path = Path(path)
    inputs = ["-f", "lavfi", "-i", source or f"testsrc2=size={size}:rate={rate}:duration={seconds}"]
    if audio:
        inputs += ["-f", "lavfi", "-i", f"sine=f=330:d={seconds}"]
    web = path.suffix == ".webm"
    codecs = ["-c:v", "libvpx-vp9" if web else "libx264", "-pix_fmt", "yuv420p"]
    if web:
        codecs += ["-deadline", "realtime", "-cpu-used", "8"]
    else:
        codecs += ["-preset", "ultrafast"]
    if audio:
        codecs += ["-c:a", "libopus" if web else "aac"]
    ff(*inputs, *codecs, *extra, str(path))


def make_audio(path, seconds=2.0, rate=44100, channels=1):
    layout = "mono" if channels == 1 else "stereo"
    ff(
        "-f",
        "lavfi",
        "-i",
        f"sine=f=440:d={seconds}:r={rate}",
        "-af",
        f"aformat=channel_layouts={layout}",
        str(path),
    )


def ffprobe(path, *entries, select=None):
    """ffprobe's JSON for the given `-show_entries` string."""
    cmd = ["ffprobe", "-v", "error"]
    if select:
        cmd += ["-select_streams", select]
    cmd += ["-show_entries", ":".join(entries), "-of", "json", str(path)]
    return json.loads(subprocess.run(cmd, capture_output=True, text=True, check=True).stdout)


def streams(path):
    """(codec_type, codec_name) of every stream."""
    out = ffprobe(path, "stream=codec_type,codec_name")
    return [(s["codec_type"], s["codec_name"]) for s in out["streams"]]


def duration(path):
    return float(ffprobe(path, "format=duration")["format"]["duration"])


def frame_rate(path):
    from fractions import Fraction

    return Fraction(ffprobe(path, "stream=r_frame_rate", select="v:0")["streams"][0]["r_frame_rate"])


def frame_size(path):
    s = ffprobe(path, "stream=width,height", select="v:0")["streams"][0]
    return s["width"], s["height"]


def comment(path):
    """The container comment tag, or "" ; for mkv and webm also the video stream's."""
    out = ffprobe(path, "format_tags", "stream_tags")  # Matroska spells its keys in capitals
    groups = [out.get("format", {}).get("tags", {}), *(s.get("tags", {}) for s in out.get("streams", []))]
    return " | ".join(v for g in groups for k, v in g.items() if k.lower() == "comment")


def frames_of(path, size=None):
    """The decoded frames of the video as RGB PIL images."""
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-i", str(path), "-f", "image2pipe", "-c:v", "bmp", "-"]
    data = subprocess.run(cmd, capture_output=True, check=True).stdout
    out, pos = [], 0
    while pos < len(data):
        n = int.from_bytes(data[pos + 2 : pos + 6], "little")
        out.append(Image.open(io.BytesIO(data[pos : pos + n])).convert("RGB"))
        pos += n
    return out


class FakeServer:
    """A local lipsync server. It paints the FACE box of every frame white and says no face for the frames of the
    request listed in `miss` as (request number, frame index) pairs; `fail_from` is the request number (1-based) from
    which it answers 500, `busy` the number of 503s to answer first, `delay` seconds to wait before an answer. Every
    request is kept in `requests` as (fps, number of frames, audio samples without the pad) and its pad in `pads`.
    `busy` is the number of GET /health answers that say busy first; `post_busy` the number of POSTs answered 503 (an
    older server without /health)."""

    def __init__(self, miss=(), fail_from=None, busy=0, delay=0.0, miss_all=False, post_busy=0):
        from clients import wire

        self.requests: list[tuple[float, int, int]] = []
        self.pads: list[tuple[int, int]] = []
        self.sizes: set[tuple[int, int]] = set()
        self.calls = 0
        self.polls = 0
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                outer.polls += 1
                data = json.dumps({"ok": True, "busy": outer.polls <= busy}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(data)

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                outer.calls += 1
                n = outer.calls
                status, ctype = 200, "application/x-tar"
                if n <= post_busy:
                    status, ctype, data = 503, "application/json", b'{"error": "busy"}'
                elif fail_from is not None and n >= fail_from:
                    status, ctype, data = 500, "application/json", b'{"error": "engine broke"}'
                else:
                    time.sleep(delay)
                    req = wire.unpack_request(body)
                    outer.requests.append((req.fps, len(req.frames), len(req.pcm) // 2 - sum(req.pad)))
                    outer.pads.append(req.pad)
                    found, frames = [], []
                    for i, raw in enumerate(req.frames):
                        ok = not miss_all and (n - post_busy, i) not in miss
                        img = Image.open(io.BytesIO(raw)).convert("RGB")
                        outer.sizes.add(img.size)
                        img.paste(
                            (255, 255, 255) if ok else (255, 0, 0), FACE
                        )  # a wrong answer for a no-face frame is red
                        buf = io.BytesIO()
                        img.save(buf, "JPEG", quality=95)
                        found.append(ok)
                        frames.append(buf.getvalue())
                    data = wire.pack_response(found, frames)
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", ctype)
                    self.send_header("Content-Length", str(len(data)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(data)
                except OSError:
                    pass

            def log_message(self, format, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(
            target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
        ).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class Host:
    """Runs main.py over stdio like the dock host and keeps every message it sends."""

    def __init__(self, tmp_path, url, server=None):
        self.server: FakeServer | None = server
        self.cwd, self.inn, self.tmp = tmp_path / "out", tmp_path / "in", tmp_path / "tmp"
        for d in (self.cwd, self.inn, self.tmp):
            d.mkdir(exist_ok=True)
        self.msgs: list[dict] = []
        self.cond = threading.Condition()
        self.env = {
            **{k: v for k, v in os.environ.items() if not k.startswith("DOCK_")},
            "TMPDIR": str(self.tmp),
            "DOCK_LIPSYNC_URL": url,
        }

    def send(self, **msg):
        assert self.p.stdin
        try:
            self.p.stdin.write(json.dumps({"jsonrpc": "2.0", **msg}) + "\n")
            self.p.stdin.flush()
        except OSError:
            pass

    def pump(self):
        assert self.p.stdout
        for line in self.p.stdout:
            with self.cond:
                self.msgs.append(json.loads(line))
                self.cond.notify_all()
        with self.cond:
            self.msgs.append({"eof": True})
            self.cond.notify_all()

    def run(self, inputs, cancel_in_flight=False):
        self.msgs.clear()
        self.p = subprocess.Popen(
            [sys.executable, str(MAIN)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            env=self.env,
            cwd=str(self.cwd),
        )
        pump = threading.Thread(target=self.pump, daemon=True)
        pump.start()
        self.send(id=1, method="initialize", params={})
        self.send(
            id=2,
            method="invoke",
            params={"command": "lipsync", "cwd": str(self.cwd), "in_dir": str(self.inn), "inputs": inputs},
        )
        if cancel_in_flight:  # the stand-in has the request and is slow: cancel now
            assert self.server
            deadline = time.monotonic() + 60
            while self.server.calls < 1 and time.monotonic() < deadline:
                time.sleep(0.02)
            self.send(method="cancel", params={})

        def found():
            return next((m for m in self.msgs if m.get("id") == 2 or m.get("eof")), None)

        with self.cond:
            assert self.cond.wait_for(found, 180), "no answer"
            answer = found()
        self.send(id=3, method="shutdown", params={})
        self.p.communicate(timeout=60)
        pump.join(10)  # its end-of-file message must not leak into the next run
        self.answer = answer
        return answer

    def logs(self, level=None):
        with self.cond:
            return [
                m["params"]["message"]
                for m in self.msgs
                if m.get("method") == "log" and level in (None, m["params"]["level"])
            ]

    def said(self):
        """What the command told as errors: log lines and the message of an error answer."""
        refused = (self.answer.get("error") or {}).get("message", "")
        return " ".join([*self.logs("error"), refused])

    def files(self):
        return sorted(p.name for p in self.cwd.iterdir())

    def leftovers(self):
        return sorted(p.name for p in self.tmp.iterdir())


@pytest.fixture
def servers():
    made: list[FakeServer] = []

    def add(**kw):
        made.append(FakeServer(**kw))
        return made[-1]

    yield add
    for s in made:
        s.close()


@pytest.fixture
def host(tmp_path, servers):
    """host(**server_options, url=None) -> a Host wired to a fresh stand-in server (as .server)."""
    hosts: list[Host] = []

    def build(url=None, **kw):
        server = servers(**kw)
        h = Host(tmp_path, url or server.url, server)
        hosts.append(h)
        return h

    yield build
    for h in hosts:
        if getattr(h, "p", None):
            h.p.kill()
            h.p.wait()
