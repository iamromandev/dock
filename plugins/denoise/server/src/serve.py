"""Host-side denoise server: wraps DeepFilterNet3 behind a small HTTP API.

POST /denoise with a RIFF WAV body (48 kHz, 16-bit int or 32-bit float, 1 or 2 channels, at most 61 s) answers
the denoised audio as a 32-bit float WAV with the same frames and channels, or 400 {"error"}.
GET /health answers {"ok": true, "engine": "dfn3"}. Binds 127.0.0.1 only; the port is DOCK_SERVER_PORT (set by dock),
DOCK_DENOISE_PORT or 7867.
"""

import json
import os
import struct
import sys
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import numpy as np

from engine import Engine

RATE = 48000
MAX_SECONDS = 61
MAX_CHANNELS = 2
MAX_BODY = MAX_SECONDS * RATE * MAX_CHANNELS * 4 + 4096  # bytes: 61 s of stereo float32 plus headers
READ_TIMEOUT = 30  # seconds a client may stall on the socket
MAX_ERROR = 300  # characters of an error message
HOSTS = ("127.0.0.1", "localhost", "host.docker.internal")  # accepted Host header names
CONTENT_TYPES = ("audio/wav", "audio/x-wav", "audio/wave")
_busy = threading.Lock()  # one denoise at a time: the model is shared; taken before a body is read


class BadAudio(ValueError):
    """The request body is not audio this server takes; the message goes to the client."""


def parse_wav(body: bytes) -> np.ndarray:
    """float32 samples shaped (frames, channels) from a 48 kHz s16 or f32 WAV; raises BadAudio."""
    if len(body) < 12 or body[:4] != b"RIFF" or body[8:12] != b"WAVE":
        raise BadAudio("body is not a WAV file")
    fmt = data = None
    pos = 12
    while pos + 8 <= len(body):
        tag, size = struct.unpack_from("<4sI", body, pos)
        chunk = body[pos + 8 : pos + 8 + size]
        if tag == b"fmt ":
            fmt = chunk
        elif tag == b"data":
            data = chunk
            break
        pos += 8 + size + (size & 1)
    if fmt is None or len(fmt) < 16 or data is None:
        raise BadAudio("WAV has no fmt or data chunk")
    tag, channels, rate, _, _, bits = struct.unpack_from("<HHIIHH", fmt)
    if tag == 0xFFFE and len(fmt) >= 26:  # extensible: the real format is the sub-format's first two bytes
        tag = struct.unpack_from("<H", fmt, 24)[0]
    if (tag, bits) not in ((1, 16), (3, 32)):
        raise BadAudio("WAV must be 16-bit integer or 32-bit float PCM")
    if rate != RATE:
        raise BadAudio(f"WAV must be {RATE} Hz")
    if not 1 <= channels <= MAX_CHANNELS:
        raise BadAudio("WAV must have 1 or 2 channels")
    width = bits // 8 * channels
    data = data[: len(data) // width * width]
    frames = len(data) // width
    if frames == 0:
        raise BadAudio("WAV has no audio")
    if frames > MAX_SECONDS * RATE:
        raise BadAudio(f"WAV is longer than {MAX_SECONDS} s")
    if bits == 16:
        samples = np.frombuffer(data, dtype="<i2").astype(np.float32) / 32768
    else:
        samples = np.frombuffer(data, dtype="<f4").astype(np.float32)
    return samples.reshape(frames, channels)


def write_wav(samples: np.ndarray) -> bytes:
    """A 32-bit float WAV of float32 samples shaped (frames, channels) at RATE."""
    channels = samples.shape[1]
    data = np.ascontiguousarray(samples, dtype="<f4").tobytes()
    fmt = struct.pack("<HHIIHH", 3, channels, RATE, RATE * channels * 4, channels * 4, 32)
    head = b"fmt " + struct.pack("<I", len(fmt)) + fmt + b"data" + struct.pack("<I", len(data))
    return b"RIFF" + struct.pack("<I", 4 + len(head) + len(data)) + b"WAVE" + head + data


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
        if self.path != "/denoise":
            return self._json(404, {"error": "not found"})
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype not in CONTENT_TYPES:
            return self._json(415, {"error": "Content-Type must be audio/wav"})
        value = self.headers.get("Content-Length", "")
        length = int(value) if value.isascii() and value.isdigit() else -1
        if length > MAX_BODY:
            return self._json(413, {"error": f"body must be at most {MAX_BODY} bytes"})
        if length <= 0:
            return self._json(400, {"error": f"body must be 1 to {MAX_BODY} bytes"})
        if not _busy.acquire(blocking=False):  # before the read: a busy server never buffers a second body
            return self._json(503, {"error": "busy: another request is being denoised"})
        try:
            try:
                body = self.rfile.read(length)
            except OSError:
                self.close_connection = True
                return
            try:
                samples = parse_wav(body)
            except BadAudio as e:
                return self._json(400, {"error": str(e)})
            del body
            try:
                out = self.engine.denoise(samples, RATE)
                data = write_wav(out)
            except Exception as e:
                traceback.print_exc(file=sys.stderr)
                message = " ".join(f"{type(e).__name__}: {e}".split())
                return self._json(500, {"error": message[:MAX_ERROR]})
        finally:
            _busy.release()
        self._send(200, data, "audio/wav")


def make_server(host, port, engine):
    handler = type("BoundHandler", (Handler,), {"engine": engine})
    return ThreadingHTTPServer((host, port), handler)


def main():
    from engine import DfnEngine

    port = int(os.environ.get("DOCK_SERVER_PORT") or os.environ.get("DOCK_DENOISE_PORT", "7867"))
    engine = DfnEngine()  # loaded once, before the port opens
    print(f"dock denoise server on http://127.0.0.1:{port}", flush=True)
    make_server("127.0.0.1", port, engine).serve_forever()


if __name__ == "__main__":
    main()
