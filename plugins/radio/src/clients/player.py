"""The radio server client: JSON requests to the player on the host, with errors in words the user can act on. Every
text it returns is untrusted: reasons are cleaned and cut before they are shown."""

import json
import os
import urllib.parse

from plugkit import net
from plugkit.cancel import Failure, open_socket
from text.clean import clean

URL_VAR = "DOCK_RADIO_URL"
DEFAULT_URL = "http://host.docker.internal:7864"
START_SERVER = "uv run --project plugins/radio/server python plugins/radio/server/src/serve.py"
TIMEOUT = 30  # seconds without data (a play checks the stream for up to about 17)
MAX_REPLY = 1_000_000  # bytes accepted in one answer


class Down(Failure):
    """The radio server cannot be reached."""


def base():
    url = (os.environ.get(URL_VAR) or DEFAULT_URL).rstrip("/")
    net.check_url(url, URL_VAR)
    return url


def refusal(status, reply, where):
    reason = reply.get("error")
    reason = clean(reason)[:200] if isinstance(reason, str) else ""
    suffix = f": {reason}" if reason else ""
    if status == 400:
        return Failure(f"the radio server refused the request{suffix}")
    if status == 403:
        return Failure(f"the radio server refused this address: it only accepts requests addressed to 127.0.0.1, "
                       f"localhost or host.docker.internal (check {URL_VAR})")
    if status == 413:
        return Failure("request too large")
    if status == 415:
        return Failure("the radio server refused the request format")
    if status == 404:
        return Failure(f"not found{suffix}")
    if status == 409:
        return Failure(f"already exists{suffix}")
    if status == 502:
        return Failure(f"the station's stream could not be opened{suffix}")
    if status == 503:
        return Failure("the radio server is busy; try again in a moment")
    if status == 500:
        return Failure(f"the radio server failed{suffix}")
    return Failure(f"the radio server at {where} answered HTTP {status}")


def probe(url, call):
    """Raises Down when nothing accepts a connection at url. plugkit reports an unreachable server as a plain
    Failure, so the plugin makes its own connection first to get a typed signal."""
    parts = urllib.parse.urlsplit(url)
    try:
        open_socket(parts.hostname, parts.port or 80, call, 10).close()
    except OSError as e:
        raise Down(f"cannot reach the radio server at {net.shown(url)}: {getattr(e, 'reason', e) or type(e).__name__}. "
                   f"Start it with `{START_SERVER}`; set {URL_VAR} if it runs elsewhere") from None


def request(url, method, path, payload, call, timeout=TIMEOUT):
    """One request; returns the JSON object of a 200 answer. Raises Down when the server cannot be reached, else Failure."""
    body = None if method == "GET" else json.dumps(payload or {}).encode()
    probe(url, call)
    status, data = net.request(url, path, body, call, service="radio", var=URL_VAR, start=START_SERVER,
                               read_timeout=timeout, max_reply=MAX_REPLY, content_type="application/json",
                               method=method)
    where = net.shown(url)
    try:
        reply = json.loads(data)
        if not isinstance(reply, dict):
            raise TypeError("not an object")
    except (ValueError, TypeError):
        if status != 200:
            raise Failure(f"the radio server at {where} answered HTTP {status}") from None
        raise Failure(f"the radio server at {where} sent a broken answer") from None
    if status != 200:
        raise refusal(status, reply, where)
    return reply


def stations(reply, key="stations"):
    """The list of station objects in an answer, or Failure when it has another shape."""
    items = reply.get(key)
    if not isinstance(items, list) or not all(isinstance(s, dict) for s in items):
        raise Failure("the radio server sent a broken answer")
    if key == "favorites" and not all(isinstance(s.get("station"), dict) for s in items):
        raise Failure("the radio server sent a broken answer")
    return items
