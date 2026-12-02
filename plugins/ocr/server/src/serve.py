"""Host-side ocr server: wraps baidu/Unlimited-OCR-2 (on Apple MPS) behind a small HTTP API.

The model needs the host GPU, so it cannot run in a container. The ocr plugin calls this server instead.
POST /ocr takes JSON {"image": base64 PNG or JPEG} and answers {"markdown": str} or {"error"}.
GET /health lists the models. Binds 127.0.0.1 only; port from DOCK_SERVER_PORT (set by dock) or DOCK_OCR_PORT (default 7863).
"""

import base64
import binascii
import json
import os
import sys
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import model

MODELS = ("unlimited-ocr-2",)
MAX_BODY = 28_000_000  # bytes
MAX_ERROR = 500  # characters of an error message
READ_TIMEOUT = 30  # seconds a client may stall on the socket
HOSTS = ("127.0.0.1", "localhost", "host.docker.internal")  # accepted Host header names
SIGNATURES = (b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff")  # PNG, JPEG
_slots = threading.BoundedSemaphore(2)  # at most one running plus one waiting page (model.py runs one at a time)


def parse(body):
    """Validate a request body. Returns the decoded image bytes; raises ValueError."""
    try:
        req = json.loads(body)
    except ValueError:
        raise ValueError("body is not valid JSON") from None
    if not isinstance(req, dict):
        raise ValueError("body must be a JSON object")
    image = req.get("image")
    if not isinstance(image, str) or not image:
        raise ValueError("image must be a non-empty base64 string")
    try:
        data = base64.b64decode(image, validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("image is not valid base64") from None
    if not data.startswith(SIGNATURES):
        raise ValueError("image must be a PNG or JPEG")
    return data


class Handler(BaseHTTPRequestHandler):
    timeout = READ_TIMEOUT

    def log_message(self, format, *args):
        pass

    def _json(self, status, obj):
        data = json.dumps(obj).encode()
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except OSError:
            self.close_connection = True  # the client is gone; keep serving others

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
            self._json(200, {"ok": True, "models": list(MODELS)})
        else:
            self._json(404, {"error": "not found"})

    def do_POST(self):
        if not self._host_ok():
            return
        if self.path != "/ocr":
            return self._json(404, {"error": "not found"})
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype != "application/json":
            return self._json(415, {"error": "Content-Type must be application/json"})
        value = self.headers.get("Content-Length", "")
        length = int(value) if value.isascii() and value.isdigit() else -1
        if length < 0:
            return self._json(400, {"error": "Content-Length must be a non-negative integer"})
        if length > MAX_BODY:
            return self._json(413, {"error": f"body must be at most {MAX_BODY} bytes"})
        try:
            body = self.rfile.read(length)
        except OSError:  # includes the read timeout
            self.close_connection = True
            return
        try:
            image = model.decode(parse(body))
        except ValueError as e:
            return self._json(400, {"error": str(e)})
        if not _slots.acquire(blocking=False):
            return self._json(503, {"error": "busy: a request is already waiting"})
        try:
            markdown = model.read_page(image)
        except Exception as e:
            traceback.print_exc(file=sys.stderr)
            message = " ".join(f"{type(e).__name__}: {e}".split())
            return self._json(500, {"error": message[:MAX_ERROR]})
        finally:
            _slots.release()
        self._json(200, {"markdown": markdown})


def make_server(host, port):
    return ThreadingHTTPServer((host, port), Handler)


def main():
    # dock starts this with DOCK_SERVER_PORT set from [server].port in plugin.toml; DOCK_OCR_PORT is for a hand start
    port = int(os.environ.get("DOCK_SERVER_PORT") or os.environ.get("DOCK_OCR_PORT", "7863"))
    print(f"dock ocr server on http://127.0.0.1:{port}", flush=True)
    make_server("127.0.0.1", port).serve_forever()


if __name__ == "__main__":
    main()
