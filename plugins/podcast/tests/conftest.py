"""A fake narrate server (a local HTTP thread), a PCM maker and the cancel reset. Adapted from plugins/video."""

import base64
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from plugkit import cancel

RATE = 24000


def pcm(seconds, fill=1):
    """`seconds` of 16-bit mono PCM at the narrate rate."""
    return bytes([fill]) * (2 * int(seconds * RATE))


class NarrateServer:
    """POST /speak: PCM of `seconds[i]` for request i (the last repeats). Request number `refuse` (1-based) is
    answered HTTP 500 with an error that quotes the text. `hook(body)` runs on each request. With `block` set, a
    request waits on `gate` and sets `blocked`."""

    def __init__(self, seconds=(0.1,), refuse=None):
        self.requests: list[dict] = []
        self.seconds, self.refuse = list(seconds), refuse
        self.hook = None
        self.gate = threading.Event()
        self.blocked = threading.Event()
        self.block = False
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                size = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(size))
                outer.requests.append(body)
                if outer.hook:
                    outer.hook(body)
                if outer.block:
                    outer.blocked.set()
                    outer.gate.wait(10)
                n = len(outer.requests)
                if n == outer.refuse:
                    status, data = 500, json.dumps({"error": "cannot read: " + body["text"]}).encode()
                else:
                    audio = pcm(outer.seconds[min(n, len(outer.seconds)) - 1])
                    status = 200
                    data = json.dumps({"audio": base64.b64encode(audio).decode(), "sample_rate": RATE}).encode()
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
        self.gate.set()
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def narrate_server():
    made: list[NarrateServer] = []

    def make(*a, **kw):
        s = NarrateServer(*a, **kw)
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


def wait_until(predicate, timeout=10):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.01)
    return False
