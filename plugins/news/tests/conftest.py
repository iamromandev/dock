"""A stdio driver: runs the plugin as a process, sends initialize and one invoke, returns the answer."""

import json
import os
import subprocess
import sys
import threading
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

MAIN = Path(__file__).resolve().parent.parent / "src" / "main.py"


class Answer:
    def __init__(self, reply, logs):
        self.reply, self.logs = reply, logs

    @property
    def error(self):
        return self.reply.get("error")

    @property
    def result(self):
        return self.reply.get("result")

    def errors(self):
        return [m for level, m in self.logs if level == "error"]


@pytest.fixture
def invoke(tmp_path):
    def run(inputs):
        env = {k: v for k, v in os.environ.items() if not k.startswith("DOCK_")}
        # a closed port: a command that reached the network would fail differently
        env["DOCK_NEWS_SEARX_URL"] = "http://127.0.0.1:9"
        msgs = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "id": 2, "method": "invoke",
             "params": {"command": "news", "args": [], "cwd": str(tmp_path), "inputs": inputs}},
            {"jsonrpc": "2.0", "id": 3, "method": "shutdown", "params": {}},
        ]
        out = subprocess.run([sys.executable, str(MAIN)], input="".join(json.dumps(m) + "\n" for m in msgs),
                             capture_output=True, text=True, env=env, timeout=60).stdout
        lines = [json.loads(line) for line in out.splitlines()]
        reply = next(m for m in lines if m.get("id") == 2)
        logs = [(m["params"]["level"], m["params"]["message"]) for m in lines if m.get("method") == "log"]
        return Answer(reply, logs)

    return run


class Run:
    """A full invoke against a fake SearXNG and a stand-in host that answers llm.chat with `replies` (the last
    repeats)."""

    def __init__(self, tmp_path, doc):
        self.cwd, self.doc, self.llm, self.paths = tmp_path, doc, [], []
        run = self

        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                run.paths.append(self.path)
                body = json.dumps(run.doc).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format, *args):
                pass

        self.httpd = HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def __call__(self, inputs, replies=("## Topic\nThings happened [1] [2].",)):
        env = {k: v for k, v in os.environ.items() if not k.startswith("DOCK_")}
        env["DOCK_NEWS_SEARX_URL"] = f"http://127.0.0.1:{self.httpd.server_port}"
        p = subprocess.Popen([sys.executable, str(MAIN)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                             env=env)
        assert p.stdin is not None and p.stdout is not None

        def send(**m):
            assert p.stdin is not None
            p.stdin.write(json.dumps({"jsonrpc": "2.0", **m}) + "\n")
            p.stdin.flush()

        send(id=1, method="initialize", params={})
        send(id=2, method="invoke", params={"command": "news", "args": [], "cwd": str(self.cwd), "inputs": inputs})
        logs, reply = [], {}
        for line in p.stdout:
            m = json.loads(line)
            if m.get("method") == "llm.chat":
                self.llm.append(m["params"])
                one = replies[min(len(self.llm), len(replies)) - 1]
                send(id=m["id"], result={"content": one, "done_reason": "stop", "prompt_tokens": 1,
                                         "answer_tokens": 1})
            elif m.get("method") == "log":
                logs.append((m["params"]["level"], m["params"]["message"]))
            elif m.get("id") == 2:
                reply = m
                send(id=3, method="shutdown", params={})
                break
        p.communicate(timeout=60)
        return Answer(reply, logs)

    def files(self):
        return sorted(f.name for f in self.cwd.iterdir())


def story(n, hours=2, **kw):
    when = datetime.now(UTC) - timedelta(hours=hours)
    return {"title": f"Story {n}", "url": f"https://site{n}.example/a", "content": f"snippet {n}",
            "publishedDate": when.strftime("%Y-%m-%dT%H:%M:%S+00:00"), **kw}


@pytest.fixture
def news(tmp_path):
    runs = []

    def make(results=(), unresponsive=()):
        r = Run(tmp_path, {"results": list(results), "unresponsive_engines": [list(u) for u in unresponsive]})
        runs.append(r)
        return r

    yield make
    for r in runs:
        r.httpd.shutdown()
        r.httpd.server_close()
