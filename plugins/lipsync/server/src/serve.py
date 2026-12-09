"""Host-side lipsync server: wraps MuseTalk behind a small HTTP API.

POST /sync with an application/x-tar body (see wire.py: at most 200 MB, at most 300 frames and 10 s of frames, at
most 300 million pixels in all, each frame a JPEG of at most 4096 px a side) answers an application/x-tar with the
frames after lip-sync and a found flag per frame, or 400 {"error"}. A refusal (503 busy, 415) is sent only after the
body has been read and thrown away, so a client that is still uploading gets the answer, not a broken pipe; a body
declared over the limit (413) or a bad Content-Length (400) is answered at once and the connection closed. The whole
upload must arrive within UPLOAD_DEADLINE seconds. GET /health answers {"ok": true, "engine": "musetalk", "busy":
bool}: clients check busy before they send a body. Binds 127.0.0.1 only; the port is DOCK_SERVER_PORT (set by dock),
DOCK_LIPSYNC_PORT or 7869.
"""

import io
import json
import os
import sys
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from PIL import Image

import wire
from engine import Engine

HOST = "127.0.0.1"
MAX_SIDE = 4096
READ_TIMEOUT = 60  # seconds a client may stall on the socket
UPLOAD_DEADLINE = 120  # seconds for a whole body: a client sending a byte a minute cannot hold the busy slot
PIECE = 64 * 1024  # bytes read (and thrown away, for a refusal) at a time
MAX_DIGITS = 12  # of a Content-Length: MAX_BODY has 9, and int() of a huge header raises
MAX_ERROR = 300  # characters of an error message
HOSTS = ("127.0.0.1", "localhost", "host.docker.internal")  # accepted Host header names
Image.MAX_IMAGE_PIXELS = MAX_SIDE * MAX_SIDE  # a decompression-bomb guard on top of the side check
_busy = threading.Lock()  # one chunk at a time: the model is shared; taken before a body is read


class BadFrames(ValueError):
    """A frame is not a JPEG this server takes; the message goes to the client."""


def check(frames):
    """Raises BadFrames unless every frame is a JPEG of one size within MAX_SIDE and the request is within the pixel
    budget. Sizes come from the headers first, then each frame is decoded once and dropped, so nothing stays in memory
    (the engine decodes again, a batch at a time)."""
    sizes = set()
    for data in frames:
        try:
            size = Image.open(io.BytesIO(data), formats=["JPEG"]).size
        except OSError, ValueError, SyntaxError, Image.DecompressionBombError:
            raise BadFrames("a frame is not a JPEG image") from None
        if max(size) > MAX_SIDE:
            raise BadFrames(f"frames must be at most {MAX_SIDE} px on each side")
        sizes.add(size)
    if len(sizes) > 1:
        raise BadFrames("all frames must have the same size")
    (w, h) = sizes.pop()
    if w * h * len(frames) > wire.MAX_PIXELS:
        raise BadFrames(
            f"at most {wire.MAX_PIXELS} pixels (width x height x frames) in one request, "
            f"this one has {w * h * len(frames)}: send fewer frames"
        )
    for data in frames:
        try:
            Image.open(io.BytesIO(data), formats=["JPEG"]).load()
        except OSError, ValueError, SyntaxError:
            raise BadFrames("a frame is not a JPEG image") from None


class Handler(BaseHTTPRequestHandler):
    timeout = READ_TIMEOUT
    engine: Engine  # set by make_server

    def log_message(self, format, *args):
        pass

    def _send(self, status, data, ctype):
        try:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except OSError:
            self.close_connection = True  # the client is gone; keep serving others

    def _json(self, status, obj):
        self._send(status, json.dumps(obj).encode(), "application/json")

    def _host_ok(self):
        host = (self.headers.get("Host") or "").lower()
        name = host.rsplit(":", 1)[0] if ":" in host else host
        if name in HOSTS:
            return True
        self._json(403, {"error": "forbidden host"})
        return False

    def _not_allowed(self):
        if self._host_ok():
            self._json(405, {"error": "method not allowed"})

    do_PUT = do_DELETE = do_PATCH = do_OPTIONS = _not_allowed

    def do_HEAD(self):
        self.send_response(405)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        if not self._host_ok():
            return
        if self.path == "/health":
            self._json(200, {"ok": True, "engine": self.engine.name, "busy": _busy.locked()})
        else:
            self._json(404, {"error": "not found"})

    def _read(self, length, keep):
        """Reads `length` body bytes in PIECE steps within UPLOAD_DEADLINE; returns them (a BytesIO) when `keep`, else
        throws them away. Raises OSError when the client stalls, is too slow or hangs up."""
        end = time.monotonic() + UPLOAD_DEADLINE
        buf = io.BytesIO() if keep else None
        left = length
        while left > 0:
            remaining = end - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("upload too slow")
            self.connection.settimeout(min(READ_TIMEOUT, remaining))
            piece = self.rfile.read(min(PIECE, left))
            if not piece:
                raise ConnectionError("client hung up")
            left -= len(piece)
            if buf:
                buf.write(piece)
        if buf:
            buf.seek(0)
        return buf

    def _refuse(self, length, status, message):
        """Answers after the body is read and dropped: a client still sending would otherwise get a broken pipe."""
        try:
            self._read(length, keep=False)
        except OSError:
            self.close_connection = True
            return
        self._json(status, {"error": message})

    def do_POST(self):
        if not self._host_ok():
            return
        if self.path != "/sync":
            return self._json(404, {"error": "not found"})
        value = self.headers.get("Content-Length", "")
        if not (value.isascii() and value.isdigit() and len(value) <= MAX_DIGITS) or int(value) <= 0:
            self.close_connection = True
            return self._json(400, {"error": f"body must be 1 to {wire.MAX_BODY} bytes"})
        length = int(value)
        if length > wire.MAX_BODY:
            self.close_connection = True  # nothing is read: the declared size alone refuses it
            return self._json(413, {"error": f"body must be at most {wire.MAX_BODY} bytes"})
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype != "application/x-tar":
            return self._refuse(length, 415, "Content-Type must be application/x-tar")
        if not _busy.acquire(blocking=False):  # a busy server never keeps a second body
            return self._refuse(length, 503, "busy: another chunk is being synced")
        try:
            try:
                raw = self._read(length, keep=True)
            except OSError:
                self.close_connection = True
                return
            try:
                req = wire.unpack_request(raw)
                raw = None  # the body is no longer needed: the frames are separate copies
                check(req.frames)
            except (wire.WireError, BadFrames) as e:
                return self._json(400, {"error": str(e)})
            try:
                out = self.engine.sync(req.frames, req.pcm, req.fps, req.pad)
                # a frame without a face goes back as the exact bytes it came in: no second JPEG generation
                data = wire.pack_response(
                    [o is not None for o in out],
                    [r if o is None else o for o, r in zip(out, req.frames, strict=True)],
                )
            except Exception as e:
                traceback.print_exc(file=sys.stderr)
                message = " ".join(f"{type(e).__name__}: {e}".split())
                return self._json(500, {"error": message[:MAX_ERROR]})
            if len(data) > wire.MAX_REPLY:
                return self._json(
                    500,
                    {
                        "error": f"the answer is too large (over {wire.MAX_REPLY} bytes): send fewer or smaller frames"
                    },
                )
        finally:
            _busy.release()
        self._send(200, data, "application/x-tar")


def make_server(port, engine):
    handler = type("BoundHandler", (Handler,), {"engine": engine})
    return ThreadingHTTPServer((HOST, port), handler)


def main():
    os.environ.setdefault("PYTORCH_ENABLE_MPS_FALLBACK", "1")  # before torch is imported
    from engine import MuseTalkEngine

    port = int(os.environ.get("DOCK_SERVER_PORT") or os.environ.get("DOCK_LIPSYNC_PORT", "7869"))
    engine = MuseTalkEngine()  # downloads missing weights, loads once, before the port opens
    print(f"dock lipsync server on http://{HOST}:{port}", flush=True)
    make_server(port, engine).serve_forever()


if __name__ == "__main__":
    main()
