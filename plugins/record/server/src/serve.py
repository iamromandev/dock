"""The record plugin's helper on the host: a small HTTP API on 127.0.0.1 that only the plugin's own container can use.

GET /health answers {"ok": true} and needs no token. Everything else needs the token of the data folder (see
secret.py) in X-Dock-Token. A request for another Host, or one a browser sent for a web page (it has an Origin), is
refused. The port is DOCK_SERVER_PORT (set by dock) or 7871.

    POST /ready   {"seconds": n}             {"mics": [{"id", "name", "default"}], "kept": [Kept]}
    POST /mics    {}                         {"mics": [..]}
    POST /start   {"mic": id, "seconds": n}  {"recording": id, "started", "until"}: the microphone is on
    POST /state   {"recording": id}          {"seconds", "ended": null, "limit", "silent", "lost" or "interrupted"}
                                             to be asked at least every 10 s, or the recording ends
    POST /stop    {"recording": id}          {"file": name in <data>/audio, "seconds", "ended", "bytes", "whole"}
                                             whole: false when the file holds clearly less than was recorded
    POST /leave   {"recording": id}          {"kept": bool}: ends it as interrupted; its client is gone
    POST /kept    {}                         {"kept": [{"recording", "started", "seconds"}], "busy"}, oldest first; one that
                                             runs or whose client asked for its state in the last 10 s is only "busy"
    POST /pack    {"recording": id}          as /stop, for a kept one
    POST /forget  {"recording": id}          {}: its files are deleted

Every other answer is {"error": reason}: 400 for a request that makes no sense, 409 while a recording runs, 410 for a
recording or microphone that is not there (any more), 501 when this is not a Mac or has no ffmpeg, 507 without room.

    start.sh [--data-dir FOLDER]      FOLDER: where the token and the audio go, for a start by hand outside a dock home
"""

import argparse
import hmac
import json
import os
import re
import select
import signal
import socket
import sys
import time
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import audio
import mics
import secret
from errors import Refusal, log
from programs import Programs
from recorder import Recorder

PORT = 7871
BODY_LIMIT = 4096
READ_TIMEOUT = 30  # seconds a client may stall on the socket
LONGEST = 4 * 3600  # seconds
HOSTS = ("127.0.0.1", "localhost", "host.docker.internal")  # accepted Host header names
ID = re.compile(r"\d{8}-\d{6}(-\d+)?", re.ASCII)


class Helper(ThreadingHTTPServer):
    token = ""  # set once the port is ours; until then every token is refused
    store: audio.Store
    recorder: Recorder
    programs: Programs
    platform: str

    def handle_error(self, request, client_address):
        log(sys.exception(), "a request")

    def server_close(self):
        if hasattr(self, "recorder"):  # not when the port was taken
            self.recorder.close()
            self.store.close()
        super().server_close()


class Handler(BaseHTTPRequestHandler):
    server: Helper
    timeout = READ_TIMEOUT

    def log_message(self, format, *args):
        pass  # a request line or an error could name a file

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

    def _refusal(self, needs_token=True) -> tuple[int, str] | None:
        """Why this request gets no answer, from its headers alone: the body is not read yet."""
        name = (self.headers.get("Host") or "").lower().rsplit(":", 1)[0]
        if name not in HOSTS:
            return 403, "forbidden host"
        if self.headers.get("Origin") is not None:
            return 403, "forbidden origin"
        given = (self.headers.get("X-Dock-Token") or "").encode()
        token = self.server.token.encode()
        if needs_token and not (token and hmac.compare_digest(given, token)):
            return 401, "wrong or missing token"
        return None

    def _handle(self):
        health = self.command == "GET" and self.path == "/health"
        refusal = self._refusal(needs_token=not health)
        if refusal:
            status, error = refusal
            return self._json(status, {"error": error})
        if health:
            return self._json(200, {"ok": True})
        route = self.routes.get(self.path) if self.command == "POST" else None
        if not route:
            return self._json(404, {"error": "not found"})
        try:
            self._json(200, route(self, self._body()))
        except Refusal as e:
            self._json(e.status, {"error": e.reason})
        except Exception as e:
            log(e, "a request")
            self._json(500, {"error": f"the helper failed ({type(e).__name__})"})

    def _body(self) -> dict:
        length = self.headers.get("Content-Length") or ""
        if not (length.isascii() and length.isdecimal()):
            raise Refusal(400, "a JSON body with its length is needed")
        if len(length) > 9 or int(length) > BODY_LIMIT:
            raise Refusal(413, "the request is too large")
        try:
            data = self.rfile.read(int(length))
            if len(data) < int(length):
                raise Refusal(400, "the request ended too early")
            body = json.loads(data)
        except (ValueError, RecursionError):
            body = None
        if not isinstance(body, dict):
            raise Refusal(400, "the body must be a JSON object")
        return body

    def _client_here(self) -> bool:
        """Whether the client still waits. It sends its request whole and then only reads, so an end of its data means
        that it closed the connection, as a cancelled command does."""
        try:
            waiting = select.poll()
            waiting.register(self.connection, select.POLLIN)
            return not waiting.poll(0) or bool(self.connection.recv(1, socket.MSG_PEEK))
        except OSError:
            return False

    def _usable(self):
        """Refuses when this computer cannot record at all."""
        if self.server.platform != "darwin":
            raise Refusal(501, "dock record works only on a Mac")
        self.server.programs.find("ffmpeg")
        self.server.programs.find("ffprobe")

    def _sweep(self):
        """Every command gets rid of old audio first, also one that is refused afterwards."""
        self.server.store.sweep(self.server.recorder.in_use())

    def _kept(self) -> list[dict]:
        return self.server.store.kept(self.server.recorder.in_use())

    def _ready(self, body: dict) -> dict:
        seconds = _seconds(body, "seconds")
        self._sweep()
        self._usable()
        self.server.recorder.check_free()
        self.server.store.check_room(seconds)
        return {"mics": mics.listing(self.server.programs), "kept": self._kept()}

    def _mics(self, body: dict) -> dict:
        _only(body)
        self._sweep()
        self._usable()
        return {"mics": mics.listing(self.server.programs)}

    def _start(self, body: dict) -> dict:
        seconds, mic = _seconds(body, "mic", "seconds"), body["mic"]
        if not isinstance(mic, str):
            raise Refusal(400, "mic must be text")
        self._usable()
        self.server.recorder.check_free()
        self.server.store.check_room(seconds)
        return self.server.recorder.start(mic, seconds, self._client_here)

    def _state(self, body: dict) -> dict:
        return self.server.recorder.state(_recording(body))

    def _stop(self, body: dict) -> dict:
        return self.server.recorder.stop(_recording(body))

    def _leave(self, body: dict) -> dict:
        return self.server.recorder.leave(_recording(body))

    def _list_kept(self, body: dict) -> dict:
        _only(body)
        self._sweep()
        self._usable()
        return {"kept": self._kept(), "busy": bool(self.server.recorder.in_use())}

    def _pack(self, body: dict) -> dict:
        name = _recording(body)
        self._usable()
        return self.server.recorder.pack(name)

    def _forget(self, body: dict) -> dict:
        self.server.recorder.forget(_recording(body))
        return {}

    routes = {  # noqa: RUF012 - read only
        "/ready": _ready, "/mics": _mics, "/start": _start, "/state": _state, "/stop": _stop, "/leave": _leave,
        "/kept": _list_kept, "/pack": _pack, "/forget": _forget,
    }

    do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = _handle


def _only(body: dict, *names: str):
    """Refuses a body with other keys than these."""
    if body.keys() != set(names):
        raise Refusal(400, f"this request needs {' and '.join(names) or 'an empty object'}, and nothing else")


def _seconds(body: dict, *names: str) -> int:
    _only(body, *names)
    seconds = body["seconds"]
    if type(seconds) is not int or not 1 <= seconds <= LONGEST:
        raise Refusal(400, f"seconds must be a whole number from 1 to {LONGEST}")
    return seconds


def _recording(body: dict) -> str:
    _only(body, "recording")
    name = body["recording"]
    if not isinstance(name, str) or not ID.fullmatch(name):
        raise Refusal(400, "recording must be the id of a recording")
    return name


def make_server(port: int, folder: Path, programs: Programs, clock: Callable[[], float], platform: str,
                now: Callable[[], float] = time.time, free: Callable[[Path], int] = audio.free) -> Helper:
    """The helper on 127.0.0.1:port, with a new token and the audio in `folder`. The port comes first: a second helper
    fails there, before it could replace the token of the one that is running. For `clock` see Recorder."""
    server = Helper(("127.0.0.1", port), Handler)
    server.programs, server.platform = programs, platform
    server.store = audio.Store(folder, programs, now, free)
    server.recorder = Recorder(server.store, programs, clock)
    try:
        server.store.clear()
        server.token = secret.write(folder)
    except BaseException:
        server.server_close()
        raise
    return server


def _stop_on_signals():
    """Makes the signals that end a program leave serve_forever, so that main can end the recording."""
    ending = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)

    def stop(*_):
        for s in ending:
            signal.signal(s, signal.SIG_IGN)  # a second one must not disturb the end of the recording
        sys.exit(0)

    for s in ending:
        signal.signal(s, stop)


def _clock() -> float:
    """Seconds that go on while the Mac sleeps, which time.monotonic does not count."""
    return time.clock_gettime(time.CLOCK_MONOTONIC)


def main(programs: Programs | None = None):
    parser = argparse.ArgumentParser(description="The record plugin's helper")
    parser.add_argument("--data-dir", type=Path,
                        help="folder for the token and the audio (default: found from the installed plugin)")
    args = parser.parse_args()
    try:
        folder = args.data_dir or secret.data_folder(Path(__file__).resolve().parents[2])
        server = make_server(
            int(os.environ.get("DOCK_SERVER_PORT") or PORT), Path(os.path.abspath(folder)),
            programs or Programs(path=os.environ.get("PATH", "")),
            clock=_clock,
            platform=sys.platform,
        )
    except (OSError, ValueError, RuntimeError) as e:
        sys.exit(f"dock record helper: {e}")
    try:
        _stop_on_signals()
        print(f"dock record helper on http://127.0.0.1:{server.server_port}", flush=True)
        server.serve_forever()
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
