"""The mac plugin's helper on the host: a small HTTP API on 127.0.0.1 that only the plugin's own container can use.

GET /health answers {"ok": true} and needs no token. Everything else needs the token of the data folder (see
secret.py) in X-Dock-Token. A request for another Host, or one a browser sent for a web page (it has an Origin), is
refused. The port is DOCK_SERVER_PORT (set by dock) or 7870.

    POST /scan       {"categories": [..]}    {"scan": id}
                     {"large": {"folders": [..], "min_mb": n, "days": n}}
    POST /scan/poll  {"scan": id}            {"done": false, "files", "bytes"} or {"done": true, "items", "skipped", "more"}
    POST /remove     {"item": id, "mode": "trash" or "delete"}      (a large file: only "trash")
                                             {"result": "moved", "deleted", "skipped" or "failed", "reason", "bytes"}

Every other answer is {"error": reason}: 400 for a request that makes no sense, 409 while something else runs, 410 for
an id that does not work (any more).

    start.sh [--data-dir FOLDER]      FOLDER: where the token goes, for a start by hand outside a dock home
"""

import argparse
import hmac
import json
import os
import platform as system
import select
import socket
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import guard
import inuse
import remove
import secret
from scans import Refusal, Scans

PORT = 7870
BODY_LIMIT = 64 * 1024
READ_TIMEOUT = 30  # seconds a client may stall on the socket
HOSTS = ("127.0.0.1", "localhost", "host.docker.internal")  # accepted Host header names


@dataclass(frozen=True)
class Programs:
    """The system programs the helper runs."""

    trash: str
    lsof: str
    ps: str
    mount: str = inuse.MOUNT  # it only reads


class Helper(ThreadingHTTPServer):
    token = ""  # set once the port is ours; until then every token is refused
    scans: Scans
    programs: Programs
    removing: threading.Lock  # held while an item is checked and removed

    def handle_error(self, request, client_address):
        self.report(sys.exception())

    def report(self, error: BaseException | None):
        """Logs only the kind of error: its message or traceback could name a file."""
        print(f"dock mac helper: {type(error).__name__} in a request", file=sys.stderr, flush=True)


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
            self.server.report(e)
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

    def _client_gone(self) -> bool:
        """Whether the client closed the connection, as a cancelled command does. It sends its request whole and then
        only reads, so an end of its data means that it is gone."""
        try:
            waiting = select.poll()
            waiting.register(self.connection, select.POLLIN)
            return bool(waiting.poll(0)) and not self.connection.recv(1, socket.MSG_PEEK)
        except OSError:
            return True

    def _scan(self, body: dict) -> dict:
        if body.keys() == {"large"}:
            wanted = body["large"]
            if not isinstance(wanted, dict) or wanted.keys() != {"folders", "min_mb", "days"}:
                raise Refusal(400, "large needs folders, min_mb and days, and nothing else")
            return {"scan": self.server.scans.start_large(**wanted)}
        if body.keys() != {"categories"}:
            raise Refusal(400, "a scan needs categories or large, and nothing else")
        return {"scan": self.server.scans.start(body["categories"])}

    def _poll(self, body: dict) -> dict:
        (scan_id,) = _strings(body, "scan")
        return self.server.scans.poll(scan_id)

    def _remove(self, body: dict) -> dict:
        item_id, mode = _strings(body, "item", "mode")
        if mode not in ("trash", "delete"):
            raise Refusal(400, "mode must be trash or delete")
        # Not waiting for the other one: whoever asked could be gone by then, and the item would still be removed.
        if not self.server.removing.acquire(blocking=False):
            raise Refusal(409, "another item is being removed")
        try:
            scans = self.server.scans
            item = scans.take(item_id, mode)
            reason = guard.check(item, scans.home, scans.uid, scans.snapshot)
            if reason is None and self._client_gone():
                reason = "nobody waits for it any more"
            if reason:
                return {"result": "skipped", "reason": reason, "bytes": 0}
            if mode == "trash":
                failure = remove.trash(item.path, self.server.programs.trash)
            else:
                failure = remove.delete(item.path, (item.device, item.inode))
        finally:
            self.server.removing.release()
        if failure:
            return {"result": "failed", "reason": failure, "bytes": 0}
        return {"result": "moved" if mode == "trash" else "deleted", "reason": None, "bytes": item.size}

    routes = {"/scan": _scan, "/scan/poll": _poll, "/remove": _remove}  # noqa: RUF012 - read only

    do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = _handle


def _strings(body: dict, *names: str) -> list[str]:
    """The values of exactly these keys, all strings."""
    if body.keys() != set(names) or not all(isinstance(v, str) for v in body.values()):
        raise Refusal(400, f"this request needs {' and '.join(names)} as text, and nothing else")
    return [body[n] for n in names]


def make_server(port: int, folder: Path, home: Path, programs: Programs, clock: Callable[[], float],
                platform: tuple[str, str], dock_home: Path | None = None) -> Helper:
    """The helper on 127.0.0.1:port for the files in `home`, with a new token in `folder`. The port comes first: a
    second helper fails there, before it could replace the token of the one that is running. For `clock` and
    `platform` see Scans. Dock's own folders are never searched for large files: .dock in the home,
    `dock_home` when it is another one, and <x> when `folder` is <x>/data/<id>, as in every dock home."""
    data = Path(os.path.abspath(folder))
    dock_folders = [home / ".dock", data]
    if dock_home:
        dock_folders.append(dock_home)
    if data.parent.name == "data":
        dock_folders.append(data.parents[1])
    uid = os.getuid()
    scans = Scans(home, clock, platform, partial(inuse.snapshot, uid, programs.lsof, programs.ps, programs.mount), uid,
                  dock_folders=dock_folders)
    server = Helper(("127.0.0.1", port), Handler)
    server.scans, server.programs, server.removing = scans, programs, threading.Lock()
    try:
        server.token = secret.write(folder)
    except BaseException:
        server.server_close()
        raise
    return server


def main():
    parser = argparse.ArgumentParser(description="The mac plugin's helper")
    parser.add_argument("--data-dir", type=Path, help="folder for the token (default: found from the installed plugin)")
    args = parser.parse_args()
    try:
        folder = args.data_dir or secret.data_folder(Path(__file__).resolve().parents[2])
        dock_home = os.environ.get("DOCK_HOME")
        server = make_server(
            int(os.environ.get("DOCK_SERVER_PORT") or PORT), folder, Path.home(),
            Programs(trash="/usr/bin/trash", lsof=inuse.LSOF, ps=inuse.PS),
            clock=partial(time.clock_gettime, time.CLOCK_MONOTONIC),  # time.monotonic stops while the Mac sleeps
            platform=(sys.platform, system.mac_ver()[0]),
            dock_home=Path(dock_home) if dock_home else None,
        )
    except (OSError, ValueError, RuntimeError) as e:
        sys.exit(f"dock mac helper: {e}")
    print(f"dock mac helper on http://127.0.0.1:{server.server_port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
