"""Host-side radio server: plays internet radio with ffplay, keeps favorites and the plugin's last search.

The radio plugin (in a container) calls this server because the sound must come out of the host. Binds 127.0.0.1
only; port from DOCK_SERVER_PORT (set by dock) or DOCK_RADIO_PORT (default 7864). See the README for the routes.
"""

import json
import os
import signal
import sys
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import meta
import player
import store
import text
import urls

MAX_BODY = 65536  # bytes
MAX_ERROR = 500  # characters of an error message
MAX_FETCHES = 2  # network checks (/play) and title lookups (/now) running at once
TITLE_TTL = 5  # seconds a stream title is reused
READ_TIMEOUT = 30  # seconds a client may stall on the socket
HOSTS = ("127.0.0.1", "localhost", "host.docker.internal")  # accepted Host header names
_lock = threading.Lock()  # around the player and the station it plays
_slots = threading.BoundedSemaphore(MAX_FETCHES)
BODYLESS = {("POST", "/stop")}  # routes that may come without a Content-Length
_station = None  # the station being played (its original url), valid while the player runs
_final = None  # the checked url that ffplay was given for it
_cache = None  # (url, expiry, title) of the last title lookup


def parse_station(obj):
    """Validate and clean one station. Returns a new dict; raises ValueError."""
    if not isinstance(obj, dict):
        raise ValueError("station must be an object")
    out = {}
    for key in ("name", "url", "country", "tags"):
        value = obj.get(key, "" if key in ("country", "tags") else None)
        if not isinstance(value, str):
            raise ValueError(f"station.{key} must be a string")
        out[key] = text.clean(value) if key != "url" else value
    bitrate = obj.get("bitrate", 0)
    if not isinstance(bitrate, int) or isinstance(bitrate, bool) or bitrate < 0:
        raise ValueError("station.bitrate must be a non-negative integer")
    out["bitrate"] = bitrate
    if not out["name"]:
        raise ValueError("station.name must not be empty")
    if not out["url"] or any(ord(c) <= 32 or ord(c) == 127 for c in out["url"]):
        raise ValueError("station.url must be a url without spaces or control characters")
    return out


def parse_name(value, what="name"):
    if not isinstance(value, str) or not text.clean(value):
        raise ValueError(f"{what} must be a non-empty string")
    return text.clean(value)


def parse_stations(obj):
    stations = obj.get("stations")
    if not isinstance(stations, list):
        raise ValueError("stations must be a list")
    if len(stations) > store.MAX_LAST:
        raise ValueError(f"stations must have at most {store.MAX_LAST} entries")
    return [parse_station(s) for s in stations]


def on_signal(signum, frame):
    player.stop()
    raise SystemExit(0)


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

    def _body(self, optional=False):
        """The parsed JSON object of the request body, or None after an error response was sent.

        With `optional`, a missing Content-Length means an empty body."""
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype != "application/json":
            self._json(415, {"error": "Content-Type must be application/json"})
            return None
        value = self.headers.get("Content-Length")
        if value is None and optional:
            value = "0"
        value = value or ""
        length = int(value) if value.isascii() and value.isdigit() else -1
        if length < 0:
            self._json(400, {"error": "Content-Length must be a non-negative integer"})
            return None
        if length > MAX_BODY:
            self._json(413, {"error": f"body must be at most {MAX_BODY} bytes"})
            return None
        try:
            body = self.rfile.read(length)
        except OSError:  # includes the read timeout
            self.close_connection = True
            return None
        try:
            obj = json.loads(body) if body else {}
        except ValueError:
            self._json(400, {"error": "body is not valid JSON"})
            return None
        if not isinstance(obj, dict):
            self._json(400, {"error": "body must be a JSON object"})
            return None
        return obj

    def _route(self, method):
        if not self._host_ok():
            return
        path = self.path.split("?", 1)[0]
        known = {m: h for (m, p), h in ROUTES.items() if p == path}
        if not known:
            return self._json(404, {"error": "not found"})
        handler = known.get(method)
        if handler is None:
            return self._json(405, {"error": "method not allowed"})
        body = {}
        if method != "GET":
            body = self._body(optional=(method, path) in BODYLESS)
            if body is None:
                return
        try:
            status, out = handler(body)
        except ValueError as e:
            status, out = 400, {"error": str(e)}
        except Exception as e:
            traceback.print_exc(file=sys.stderr)
            message = " ".join(f"{type(e).__name__}: {e}".split())
            status, out = 500, {"error": message[:MAX_ERROR]}
        self._json(status, out)

    def do_GET(self):
        self._route("GET")

    def do_POST(self):
        self._route("POST")

    def do_PUT(self):
        self._route("PUT")

    def do_DELETE(self):
        self._route("DELETE")

    def do_PATCH(self):
        if self._host_ok():
            self._json(405, {"error": "method not allowed"})

    do_OPTIONS = do_PATCH

    def do_HEAD(self):
        self.send_response(405)
        self.send_header("Content-Length", "0")
        self.end_headers()


def health(_):
    return 200, {"ok": True}


def play(body):
    global _station, _final
    station = parse_station(body.get("station"))
    if not _slots.acquire(blocking=False):
        return 503, {"error": "busy: too many lookups are running"}
    try:
        final = urls.check(station["url"])  # may block on the network, so it runs outside the lock
    finally:
        _slots.release()
    with _lock:
        try:
            player.start(final)
        except player.NoPlayer as e:
            _station = _final = None
            return 500, {"error": str(e)}
        except player.StreamFailed as e:
            _station = _final = None
            return 502, {"error": str(e)}
        _station, _final = station, final
    return 200, {"playing": station}


def stop(_):
    global _station, _final
    with _lock:
        _station = _final = None
        return 200, {"stopped": player.stop()}


def now(_):
    global _cache
    with _lock:
        playing = player.state() is not None
        station, final = (_station, _final) if playing else (None, None)
        cached = _cache if _cache and _cache[0] == final and _cache[1] > time.monotonic() else None
    if station is None:
        return 200, {"station": None, "title": None}
    if cached:
        return 200, {"station": station, "title": cached[2]}
    if not _slots.acquire(blocking=False):
        return 503, {"error": "busy: too many lookups are running"}
    try:
        title = meta.title(final)
    finally:
        _slots.release()
    with _lock:
        _cache = (final, time.monotonic() + TITLE_TTL, title)
    return 200, {"station": station, "title": title}


def last_get(_):
    return 200, {"stations": store.last()}


def last_put(body):
    stations = parse_stations(body)
    store.set_last(stations)
    return 200, {"stations": len(stations)}


def favorites_get(_):
    return 200, {"favorites": store.favorites()}


def favorites_add(body):
    name = parse_name(body.get("name"))
    station = parse_station(body.get("station"))
    try:
        store.add(name, station)
    except store.Conflict:
        return 409, {"error": "a favorite with that name exists"}
    except store.Full:
        return 400, {"error": f"at most {store.MAX_FAVORITES} favorites"}
    return 200, {"saved": {"name": name, "station": station}}


def favorites_remove(body):
    name = parse_name(body.get("name"))
    try:
        store.remove(name)
    except store.NotFound:
        return 404, {"error": "no favorite with that name"}
    return 200, {"removed": name}


ROUTES = {
    ("GET", "/health"): health,
    ("POST", "/play"): play,
    ("POST", "/stop"): stop,
    ("GET", "/now"): now,
    ("PUT", "/last"): last_put,
    ("GET", "/last"): last_get,
    ("GET", "/favorites"): favorites_get,
    ("POST", "/favorites"): favorites_add,
    ("DELETE", "/favorites"): favorites_remove,
}


def make_server(host, port):
    return ThreadingHTTPServer((host, port), Handler)


def main():
    # dock starts this with DOCK_SERVER_PORT set from [server].port in plugin.toml; DOCK_RADIO_PORT is for a hand start
    port = int(os.environ.get("DOCK_SERVER_PORT") or os.environ.get("DOCK_RADIO_PORT", "7864"))
    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    print(f"dock radio server on http://127.0.0.1:{port}", file=sys.stderr, flush=True)
    make_server("127.0.0.1", port).serve_forever()


if __name__ == "__main__":
    main()
