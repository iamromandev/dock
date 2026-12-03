"""Fake image and narrate servers (local HTTP threads), a PNG maker and the cancel reset."""

import base64
import json
import struct
import threading
import time
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from plugkit import cancel

RATE = 24000


def png(width, height, color=(200, 80, 40)):
    """A valid solid-colour PNG."""
    def chunk(kind, data):
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    row = b"\x00" + bytes(color) * width
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(row * height)) + chunk(b"IEND", b""))


def pcm(seconds, fill=1):
    """`seconds` of 16-bit mono PCM at the narrate rate."""
    return bytes([fill]) * (2 * int(seconds * RATE))


class Fake:
    """A local HTTP server. `handle(self, body)` returns (status, bytes) and may block on `gate`."""

    def __init__(self):
        self.requests: list[dict] = []
        self.gate = threading.Event()
        self.blocked = threading.Event()  # set once a request is waiting on the gate
        self.block = False
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                size = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(size))
                outer.requests.append({"path": self.path, "body": body})
                if outer.block:
                    outer.blocked.set()
                    outer.gate.wait(10)
                status, data = outer.handle(body)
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

    def handle(self, body):
        raise NotImplementedError

    def close(self):
        self.gate.set()
        self.server.shutdown()
        self.server.server_close()


class ImageServer(Fake):
    """POST /generate: progress lines, then a PNG of the requested size (or `force_size`) and a seed (the one
    asked for, else `seed`). `raw` replaces the whole answer."""

    def __init__(self, seed=1234, force_size=None, raw=None, status=200):
        super().__init__()
        self.seed, self.force_size, self.raw, self.status = seed, force_size, raw, status

    def handle(self, body):
        if self.raw is not None:
            return self.status, self.raw
        width, height = self.force_size or (body["width"], body["height"])
        seed = body["seed"] if body.get("seed") is not None else self.seed
        lines = [{"step": 1, "steps": 2}, {"step": 2, "steps": 2},
                 {"png": base64.b64encode(png(width, height)).decode(), "seed": seed}]
        return 200, "".join(json.dumps(x) + "\n" for x in lines).encode()


class NarrateServer(Fake):
    """POST /speak: PCM of `seconds[i]` for request i (the last repeats). `raw_pcm` replaces the audio."""

    def __init__(self, seconds=(1.0,), raw_pcm=None):
        super().__init__()
        self.seconds, self.raw_pcm = list(seconds), raw_pcm

    def texts(self):
        return [r["body"]["text"] for r in self.requests]

    def handle(self, body):
        audio = self.raw_pcm if self.raw_pcm is not None else pcm(self.seconds[min(len(self.requests), len(self.seconds)) - 1])
        return 200, json.dumps({"audio": base64.b64encode(audio).decode(), "sample_rate": RATE}).encode()


@pytest.fixture
def servers():
    made: list[Fake] = []

    def make(kind, *a, **kw):
        s = kind(*a, **kw)
        made.append(s)
        return s

    yield make
    for s in made:
        s.close()


@pytest.fixture(autouse=True)
def reset_cancel():
    cancel.cancelled.clear()
    yield
    cancel.cancelled.clear()


def wait_until(predicate, timeout=5):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.01)
    return False
