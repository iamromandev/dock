"""A driver that runs main.py over stdio like the dock host (no Docker) against a stand-in bgremove server."""

import io
import json
import os
import struct
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from PIL import Image

MAIN = Path(__file__).resolve().parent.parent / "src" / "main.py"


def gradient(w, h):
    """A mask that grows from 0 on the left to 255 on the right."""
    return Image.frombytes("L", (w, h), bytes(x * 255 // (w - 1) for x in range(w)) * h)


def swapped_profile():
    """An RGB profile that is not sRGB: the sRGB one with its red and green primaries swapped."""
    from PIL import ImageCms

    data = bytearray(ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes())
    offsets = {}
    for i in range(struct.unpack(">I", data[128:132])[0]):
        sig, offset, _ = struct.unpack(">4sII", data[132 + 12 * i : 144 + 12 * i])
        offsets[sig] = offset
    r, g = offsets[b"rXYZ"] + 8, offsets[b"gXYZ"] + 8  # the XYZ numbers follow the 8-byte tag header
    data[r : r + 12], data[g : g + 12] = bytes(data[g : g + 12]), bytes(data[r : r + 12])
    return bytes(data)


class FakeServer:
    """A local bgremove server. It answers a gradient mask of the size it was sent; `fail` makes every request a 500,
    `busy` is the number of 503s to answer first, `blank` answers an all-zero mask, `delay` is seconds to wait before a mask. `sizes` keeps the posted sizes."""

    def __init__(self, fail=False, busy=0, blank=False, delay=0.0):
        self.sizes: list[tuple[int, int]] = []
        self.calls = 0
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                outer.calls += 1
                status, ctype = 200, "image/png"
                if outer.calls <= busy:
                    status, ctype, data = 503, "application/json", b'{"error": "busy"}'
                elif fail:
                    status, ctype, data = 500, "application/json", b'{"error": "engine broke"}'
                else:
                    time.sleep(delay)
                    size = Image.open(io.BytesIO(body)).size
                    outer.sizes.append(size)
                    mask = Image.new("L", size, 0) if blank else gradient(*size)
                    buf = io.BytesIO()
                    mask.save(buf, "PNG")
                    data = buf.getvalue()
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
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()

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
        self.env = {**{k: v for k, v in os.environ.items() if not k.startswith("DOCK_")}, "TMPDIR": str(self.tmp),
                    "DOCK_BGREMOVE_URL": url}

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
        self.p = subprocess.Popen([sys.executable, str(MAIN)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, text=True, env=self.env, cwd=str(self.cwd))
        pump = threading.Thread(target=self.pump, daemon=True)
        pump.start()
        self.send(id=1, method="initialize", params={})
        self.send(id=2, method="invoke", params={"command": "bgremove", "cwd": str(self.cwd), "in_dir": str(self.inn),
                                                 "inputs": inputs})

        if cancel_in_flight:  # the stand-in has the request and is slow: cancel now
            assert self.server
            deadline = time.monotonic() + 30
            while self.server.calls < 1 and time.monotonic() < deadline:
                time.sleep(0.02)
            self.send(method="cancel", params={})

        def found():
            return next((m for m in self.msgs if m.get("id") == 2 or m.get("eof")), None)

        with self.cond:
            assert self.cond.wait_for(found, 120), "no answer"
            answer = found()
        self.send(id=3, method="shutdown", params={})
        self.p.communicate(timeout=60)
        pump.join(10)  # its end-of-file message must not leak into the next run
        self.answer = answer
        return answer

    def logs(self, level=None):
        with self.cond:
            return [m["params"]["message"] for m in self.msgs
                    if m.get("method") == "log" and level in (None, m["params"]["level"])]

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
