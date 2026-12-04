"""Local news search server: SearXNG's web app on 127.0.0.1, with only news engines, JSON output on.

The news plugin calls GET /search?q=...&format=json&categories=news. The settings are written fresh into a
temp folder on each start with a random secret key. Port from DOCK_SERVER_PORT (set by dock) or PORT (default 7866).

Only requests whose Host header names 127.0.0.1, localhost or host.docker.internal are served (403 otherwise).
The process runs with TZ=UTC so a date SearXNG reads without a zone really is UTC.
"""

import os
import secrets
import socket
import sys
import tempfile
import time
from pathlib import Path

DEFAULT_PORT = 7866
HOST = "127.0.0.1"
HOSTS = ("127.0.0.1", "localhost", "host.docker.internal")  # accepted Host header names
NEWS_ENGINES = ("duckduckgo news", "brave.news", "wikinews", "qwant news", "mojeek news")
# kept but disabled: the news engines above borrow their HTTP network, and SearXNG refuses to start without it
NETWORK_ENGINES = ("qwant", "mojeek", "brave")


def parse_port(value):
    """The port in `value` (a string or None); the default when it is empty. Raises ValueError."""
    if value is None or value == "":
        return DEFAULT_PORT
    if not value.isascii() or not value.isdigit():
        raise ValueError(f"port must be a whole number, got {value!r}")
    port = int(value)
    if not 1024 <= port <= 65535:
        raise ValueError(f"port must be 1024..65535, got {port}")
    return port


def make_secret():
    return secrets.token_hex(32)


def build_settings(secret_key):
    """The settings.yml content as a dict: SearXNG's defaults cut down to the news engines, all enabled."""
    return {
        "use_default_settings": {"engines": {"keep_only": [*NEWS_ENGINES, *NETWORK_ENGINES]}},
        "general": {"instance_name": "dock news", "enable_metrics": False},
        "search": {"formats": ["html", "json"]},
        "server": {
            "bind_address": HOST,
            "secret_key": secret_key,
            "limiter": False,
            "public_instance": False,
        },
        "engines": [
            *({"name": name, "disabled": False} for name in NEWS_ENGINES),
            *({"name": name, "disabled": True} for name in NETWORK_ENGINES),
        ],
    }


def write_settings(folder, settings):
    """Write `settings` as settings.yml in `folder`; its path."""
    import yaml

    path = Path(folder) / "settings.yml"
    path.write_text(yaml.safe_dump(settings))
    return path


def host_guard(app):
    """The WSGI `app` that answers 403 unless the Host header (port ignored) is one of HOSTS."""

    def guarded(environ, start_response):
        host = (environ.get("HTTP_HOST") or "").lower()
        if host.rsplit(":", 1)[0] in HOSTS:
            return app(environ, start_response)
        body = b"forbidden host\n"
        start_response("403 Forbidden", [("Content-Type", "text/plain"), ("Content-Length", str(len(body)))])
        return [body]

    return guarded


def port_free(port):
    with socket.socket() as sock:
        try:
            sock.bind((HOST, port))
        except OSError:
            return False
    return True


def main():
    try:
        port = parse_port(os.environ.get("DOCK_SERVER_PORT") or os.environ.get("PORT"))
    except ValueError as e:
        sys.exit(f"news server: {e}")
    if not port_free(port):
        sys.exit(f"news server: port {port} is already in use; stop the other program or set DOCK_SERVER_PORT")
    os.environ["TZ"] = "UTC"  # naive dates from SearXNG are then UTC
    time.tzset()
    with tempfile.TemporaryDirectory() as folder:
        os.environ["SEARXNG_SETTINGS_PATH"] = str(write_settings(folder, build_settings(make_secret())))
        # imported only now: SearXNG reads the settings path when it loads
        try:
            from searx.webapp import app
            from waitress import serve
        except Exception as e:
            sys.exit(f"news server: cannot start SearXNG: {type(e).__name__}: {e}".splitlines()[0])

        serve(host_guard(app), host=HOST, port=port)


if __name__ == "__main__":
    main()
