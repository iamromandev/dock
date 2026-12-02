"""A local HTTP server to stand in for the web, and a driver that runs main.py over stdio (no Docker, no internet)."""

import json
import os
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

MAIN = Path(__file__).resolve().parent.parent / "src" / "main.py"


def reply(h, status=200, body=b"", ctype="text/html; charset=utf-8", headers=None, length=True):
    h.send_response(status)
    if ctype:
        h.send_header("Content-Type", ctype)
    for k, v in (headers or {}).items():
        h.send_header(k, v)
    if length:
        h.send_header("Content-Length", str(len(body)))
    h.end_headers()
    h.wfile.write(body)


class Site:
    """routes: path -> function(handler). Unknown paths answer 404. `release` lets a stalled handler end."""

    def __init__(self, routes):
        self.routes = routes
        self.hits: list[str] = []
        self.release = threading.Event()
        site = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                site.hits.append(self.path)
                route = site.routes.get(self.path.partition("?")[0])
                if route is None:
                    reply(self, 404, b"nothing here")
                else:
                    try:
                        route(self)
                    except OSError:
                        pass

            def log_message(self, format, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        threading.Thread(target=lambda: self.server.serve_forever(0.02), daemon=True).start()

    def url(self, path="/"):
        return f"http://127.0.0.1:{self.port}{path}"

    def close(self):
        self.release.set()
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def serve():
    sites = []

    def make(routes):
        sites.append(Site(routes))
        return sites[-1]

    yield make
    for s in sites:
        s.close()


@dataclass
class Result:
    answer: dict
    logs: list = field(default_factory=list)
    seconds: float = 0.0

    @property
    def code(self):
        return self.answer.get("result", {}).get("exit_code")

    @property
    def outputs(self):
        return self.answer.get("result", {}).get("outputs")

    def said(self, level=None):
        return [m for lv, m in self.logs if level in (None, lv)]


class Session:
    """One main.py process: start an invoke, optionally cancel it, then read the answer."""

    def __init__(self, inputs, out_dir, env=None):
        full_env = {**os.environ, "DOCK_WEB_ALLOW_PRIVATE": "1", **(env or {})}
        self.p = subprocess.Popen([sys.executable, str(MAIN)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                                  env=full_env, cwd=str(out_dir))
        self.started = time.monotonic()
        self.lines = []
        self.timer = threading.Timer(60, self.p.kill)
        self.timer.start()
        self.send(id=1, method="initialize", params={})
        self.send(id=2, method="invoke", params={"command": "web", "inputs": inputs, "cwd": str(out_dir)})

    def send(self, **msg):
        assert self.p.stdin
        self.p.stdin.write(json.dumps({"jsonrpc": "2.0", **msg}) + "\n")
        self.p.stdin.flush()

    def wait_for_log(self, text):
        assert self.p.stdout
        while True:
            line = self.p.stdout.readline()
            assert line, f"plugin ended before the log line {text!r}"
            self.lines.append(json.loads(line))
            if text in str(self.lines[-1].get("params", {}).get("message", "")):
                return

    def cancel(self):
        self.send(method="cancel", params={"id": 2})

    def finish(self):
        assert self.p.stdout
        self.send(id=3, method="shutdown", params={})
        for line in self.p.stdout:
            self.lines.append(json.loads(line))
        self.p.wait()
        self.timer.cancel()
        by_id = {m.get("id"): m for m in self.lines if "id" in m and "method" not in m}
        notes = [m for m in self.lines if "method" in m]
        return Result(by_id[2], [(m["params"]["level"], m["params"]["message"]) for m in notes if m["method"] == "log"],
                      time.monotonic() - self.started)


class Web:
    """web(inputs, env=None) -> Result. The out folder is tmp_path/out."""

    def __init__(self, out):
        self.out = out

    def __call__(self, inputs, env=None):
        return Session(inputs, self.out, env).finish()

    def start(self, inputs, env=None):
        return Session(inputs, self.out, env)


@pytest.fixture
def web(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    return Web(out)
