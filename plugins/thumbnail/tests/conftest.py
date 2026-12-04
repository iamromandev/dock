"""Shared fakes: a fake image server (a local HTTP thread) and the cancel reset."""

import base64
import io
import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from PIL import Image

from plugkit import cancel


def png(size, colour=(40, 90, 160)):
    buf = io.BytesIO()
    Image.new("RGB", size, colour).save(buf, "PNG")
    return buf.getvalue()


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class ImageServer:
    """POST /generate: streams NDJSON. By default two progress lines, then a solid-colour PNG of the requested size
    and the requested seed (or 7). `lines` replaces the answer: a list of dicts or raw bytes. With `block` set, a
    request waits on `gate` after setting `blocked`."""

    def __init__(self, lines=None, colour=(40, 90, 160)):
        self.requests: list[dict] = []
        self.lines, self.colour = lines, colour
        self.gate, self.blocked, self.block = threading.Event(), threading.Event(), False
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                outer.requests.append(body)
                if outer.block:
                    outer.blocked.set()
                    outer.gate.wait(10)
                lines = outer.lines
                if lines is None:
                    data = png((body["width"], body["height"]), outer.colour)
                    lines = [{"step": 1, "steps": 2}, {"step": 2, "steps": 2},
                             {"png": base64.b64encode(data).decode(), "seed": body.get("seed", 7)}]
                self.send_response(200)
                self.send_header("Content-Type", "application/x-ndjson")
                self.send_header("Connection", "close")
                self.end_headers()
                try:
                    for line in lines:
                        self.wfile.write(line if isinstance(line, bytes) else json.dumps(line).encode() + b"\n")
                        self.wfile.flush()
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
def image_server():
    made: list[ImageServer] = []

    def make(*a, **kw):
        s = ImageServer(*a, **kw)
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
