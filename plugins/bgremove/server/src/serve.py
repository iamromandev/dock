"""Host-side bgremove server: wraps BiRefNet-lite behind a small HTTP API.

POST /mask with a PNG or JPEG body (at most 25 MB, at most 2048 px on either side) answers a PNG L mask of the same
size (255 = subject), or 400 {"error"}. GET /health answers {"ok": true, "engine": "birefnet-lite"}. Binds
127.0.0.1 only; the port is DOCK_SERVER_PORT (set by dock), DOCK_BGREMOVE_PORT or 7868.
"""

import io
import json
import os
import sys
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from PIL import Image

from engine import Engine

MAX_SIDE = 2048
MAX_BODY = 25_000_000  # bytes
READ_TIMEOUT = 30  # seconds a client may stall on the socket
MAX_ERROR = 300  # characters of an error message
HOSTS = ("127.0.0.1", "localhost", "host.docker.internal")  # accepted Host header names
CONTENT_TYPES = ("image/png", "image/jpeg")
FORMATS = ("PNG", "JPEG")
Image.MAX_IMAGE_PIXELS = MAX_SIDE * MAX_SIDE  # a decompression-bomb guard on top of the side check
_busy = threading.Lock()  # one mask at a time: the model is shared; taken before a body is read


class BadImage(ValueError):
    """The request body is not an image this server takes; the message goes to the client."""


def decode(body: bytes) -> Image.Image:
    """An RGB image from PNG or JPEG bytes; raises BadImage for anything else or a side over MAX_SIDE."""
    try:
        img = Image.open(io.BytesIO(body), formats=FORMATS)
        if max(img.size) > MAX_SIDE:
            raise BadImage(f"image must be at most {MAX_SIDE} px on each side")
        img.load()
        return img.convert("RGB")
    except BadImage:
        raise
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as e:
        raise BadImage(f"body is not a PNG or JPEG image: {type(e).__name__}") from None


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
            self._json(200, {"ok": True, "engine": self.engine.name})
        else:
            self._json(404, {"error": "not found"})

    def do_POST(self):
        if not self._host_ok():
            return
        if self.path != "/mask":
            return self._json(404, {"error": "not found"})
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype not in CONTENT_TYPES:
            return self._json(415, {"error": "Content-Type must be image/png or image/jpeg"})
        value = self.headers.get("Content-Length", "")
        length = int(value) if value.isascii() and value.isdigit() else -1
        if length > MAX_BODY:
            return self._json(413, {"error": f"body must be at most {MAX_BODY} bytes"})
        if length <= 0:
            return self._json(400, {"error": f"body must be 1 to {MAX_BODY} bytes"})
        if not _busy.acquire(blocking=False):  # before the read: a busy server never buffers a second body
            return self._json(503, {"error": "busy: another image is being cut out"})
        try:
            try:
                body = self.rfile.read(length)
            except OSError:
                self.close_connection = True
                return
            try:
                img = decode(body)
            except BadImage as e:
                return self._json(400, {"error": str(e)})
            del body
            try:
                mask = self.engine.mask(img)
                buf = io.BytesIO()
                mask.convert("L").save(buf, "PNG")
                data = buf.getvalue()
            except Exception as e:
                traceback.print_exc(file=sys.stderr)
                message = " ".join(f"{type(e).__name__}: {e}".split())
                return self._json(500, {"error": message[:MAX_ERROR]})
        finally:
            _busy.release()
        self._send(200, data, "image/png")


def make_server(host, port, engine):
    handler = type("BoundHandler", (Handler,), {"engine": engine})
    return ThreadingHTTPServer((host, port), handler)


def main():
    from engine import BiRefNetEngine

    port = int(os.environ.get("DOCK_SERVER_PORT") or os.environ.get("DOCK_BGREMOVE_PORT", "7868"))
    engine = BiRefNetEngine()  # loaded once, before the port opens
    print(f"dock bgremove server on http://127.0.0.1:{port}", flush=True)
    make_server("127.0.0.1", port, engine).serve_forever()


if __name__ == "__main__":
    main()
