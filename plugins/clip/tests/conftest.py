"""A driver that runs main.py over stdio (no Docker) against a fake Whisper server and a stand-in host that answers
llm.chat. Adapted from plugins/dub and plugins/subtitle (plugins cannot import each other)."""

import json
import os
import shutil
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from plugkit import cancel

MAIN = Path(__file__).resolve().parent.parent / "src" / "main.py"
HAVE_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None
needs_ffmpeg = pytest.mark.skipif(not HAVE_FFMPEG, reason="ffmpeg and ffprobe are not on PATH")


def has_libass():
    if not HAVE_FFMPEG:
        return False
    out = subprocess.run(["ffmpeg", "-hide_banner", "-filters"], capture_output=True, text=True).stdout
    return " subtitles " in out


@pytest.fixture(scope="session", autouse=True)
def libass_required():
    """CLIP_REQUIRE_LIBASS=1 (the Docker run) turns a missing libass into a failure, so no caption test can skip silently."""
    if os.environ.get("CLIP_REQUIRE_LIBASS") == "1" and not has_libass():
        pytest.fail("CLIP_REQUIRE_LIBASS=1 but this ffmpeg has no libass", pytrace=False)


@pytest.fixture(autouse=True)
def reset_cancel():
    cancel.cancelled.clear()


def ff(*args):
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", *args], check=True, stdin=subprocess.DEVNULL)


def make_video(path, seconds=60):
    """A tiny video with sound, `seconds` long."""
    ff("-f", "lavfi", "-i", f"color=size=32x32:rate=1:duration={seconds}", "-f", "lavfi", "-i",
       f"anullsrc=d={seconds}:r=8000", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-b:a", "8k", str(path))


def make_audio_only(path):
    ff("-f", "lavfi", "-i", "sine=duration=30", str(path))


class FakeServer:
    """A local HTTP thread. `answer(path, body)` returns (status, JSON object); each request is recorded in `requests`."""

    def __init__(self, answer):
        self.requests: list[tuple[str, bytes]] = []

        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                outer.requests.append((self.path, body))
                status, obj = answer(self.path, body)
                data = json.dumps(obj).encode()
                try:
                    self.send_response(status)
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
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def whisper_server(segments, language="en"):
    return FakeServer(lambda path, body: (200, {"language": language, "segments": segments}))


class Host:
    """Runs main.py over stdio like the dock host: answers llm.chat with `reply(system, text)` and keeps every other
    message."""

    def __init__(self, tmp_path, whisper, reply):
        self.whisper, self.reply = whisper, reply
        self.cwd, self.inn, self.tmp = tmp_path / "out", tmp_path / "in", tmp_path / "tmp"
        for d in (self.cwd, self.inn, self.tmp):
            d.mkdir(exist_ok=True)
        self.llm: list[dict] = []
        self.msgs: list[dict] = []
        self.cond, self.lock = threading.Condition(), threading.Lock()
        self.env = {**{k: v for k, v in os.environ.items() if not k.startswith("DOCK_")}, "TMPDIR": str(self.tmp),
                    "DOCK_TRANSCRIBE_URL": whisper.url}

    def send(self, **msg):
        with self.lock:
            assert self.p.stdin
            try:
                self.p.stdin.write(json.dumps({"jsonrpc": "2.0", **msg}) + "\n")
                self.p.stdin.flush()
            except OSError:
                pass

    def pump(self):
        assert self.p.stdout
        for line in self.p.stdout:
            msg = json.loads(line)
            if msg.get("method") == "llm.chat":
                self.llm.append(msg["params"])
                content = self.reply(msg["params"]["system"], msg["params"]["text"])
                self.send(id=msg["id"], result={"content": content, "done_reason": "stop", "prompt_tokens": 1,
                                                "answer_tokens": 1})
                continue
            with self.cond:
                self.msgs.append(msg)
                self.cond.notify_all()
        with self.cond:
            self.msgs.append({"eof": True})
            self.cond.notify_all()

    def run(self, inputs):
        self.p = subprocess.Popen([sys.executable, str(MAIN)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, text=True, env=self.env, cwd=str(self.cwd))
        threading.Thread(target=self.pump, daemon=True).start()
        self.send(id=1, method="initialize", params={})
        self.send(id=2, method="invoke", params={"command": "clip", "cwd": str(self.cwd), "in_dir": str(self.inn),
                                                 "inputs": inputs})

        def found():
            return next((m for m in self.msgs if m.get("id") == 2 or m.get("eof")), None)

        with self.cond:
            assert self.cond.wait_for(found, 60), "no answer"
            answer = found()
        self.send(id=3, method="shutdown", params={})
        self.p.communicate(timeout=60)
        return answer

    def logs(self, level=None):
        with self.cond:
            return [m["params"]["message"] for m in self.msgs
                    if m.get("method") == "log" and level in (None, m["params"]["level"])]

    def said(self):
        """What the command told as errors."""
        return " ".join(self.logs("error"))

    def files(self):
        return sorted(p.name for p in self.cwd.iterdir())


@pytest.fixture
def servers():
    made: list[FakeServer] = []

    def add(server):
        made.append(server)
        return server

    yield add
    for s in made:
        s.close()


@pytest.fixture
def host(tmp_path, servers):
    """host(segments, reply) -> a Host wired to a fresh fake Whisper server (as .whisper); segments are
    (start, end, text) tuples, `reply(system, text)` is the model's answer."""
    hosts: list[Host] = []

    def build(segments=((0.0, 30.0, "hello there"), (30.0, 60.0, "how are you")), reply=lambda system, text: "[]",
              language="en"):
        whisper = servers(whisper_server([{"start": a, "end": b, "text": t} for a, b, t in segments], language))
        h = Host(tmp_path, whisper, reply)
        hosts.append(h)
        return h

    yield build
    for h in hosts:
        if getattr(h, "p", None):
            h.p.kill()
            h.p.wait()


needs_libass = pytest.mark.skipif(not has_libass(), reason="this ffmpeg has no libass (no subtitles filter)")


def ffprobe(path):
    """The first video stream's (codec, width, height), the first audio codec and the container duration."""
    out = subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
                         check=True, capture_output=True, text=True).stdout
    info = json.loads(out)
    video = next(s for s in info["streams"] if s["codec_type"] == "video")
    audio = next(s for s in info["streams"] if s["codec_type"] == "audio")
    return {"video": video["codec_name"], "size": (video["width"], video["height"]), "audio": audio["codec_name"],
            "duration": float(info["format"]["duration"])}
