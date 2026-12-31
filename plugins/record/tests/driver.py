"""Runs src/main.py over stdio as the dock host does, and answers its questions; and a stand-in for the helper."""

import json
import os
import subprocess
import sys
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

MAIN = Path(__file__).resolve().parent.parent / "src" / "main.py"
EOF = object()  # the answer of a user whose input has ended
SILENT = object()  # no answer at all: what the host does with an open question once the user pressed Ctrl-C
LOST = 0  # a status of the stand-in: the connection ends without an answer


class StandIn(ThreadingHTTPServer):
    """A helper with scripted answers. `answers` has a list of (status, JSON) for each path: they are given in order,
    and the last one again and again. A callable gets the request's body and gives the answer."""

    daemon_threads = True

    def __init__(self, answers: dict[str, list] | None = None):
        super().__init__(("127.0.0.1", 0), _Handler)
        self.url = f"http://127.0.0.1:{self.server_port}"
        self.answers: dict[str, list] = answers or {}
        self.asked: list[tuple[str, str | None, dict]] = []
        self.news = threading.Condition()
        self._thread = threading.Thread(target=self.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        self._thread.start()

    def bodies(self, path: str) -> list[dict]:
        with self.news:
            return [body for asked, _, body in self.asked if asked == path]

    def paths(self) -> list[str]:
        """What was asked, in order, without the watching."""
        with self.news:
            return [path for path, _, _ in self.asked if path != "/state"]

    def until(self, path: str, times: int = 1):
        """Waits until `path` was asked so often."""
        with self.news:
            assert self.news.wait_for(lambda: sum(p == path for p, _, _ in self.asked) >= times, 10), path

    def close(self):
        self.shutdown()
        self.server_close()


class _Handler(BaseHTTPRequestHandler):
    server: StandIn

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        with self.server.news:
            self.server.asked.append((self.path, self.headers["X-Dock-Token"], body))
            script = self.server.answers.get(self.path) or [(404, {"error": f"no answer for {self.path}"})]
            answer = script.pop(0) if len(script) > 1 else script[0]
            self.server.news.notify_all()
        status, reply = answer(body) if callable(answer) else answer
        if status == LOST:
            return
        data = json.dumps(reply).encode()
        try:
            self.send_response(status)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except OSError:  # the plugin hung up
            pass

    def log_message(self, format, *args):
        pass


class Host:
    """One run of `dock record`. `answers` are the lines the user types, in order; a callable is called first, with this
    host, and gives the line. A question with no answer left fails the test."""

    def __init__(self, url: str, data_dir: Path, cwd: Path, inputs: dict, answers=()):
        self.answers: list[str | object | Callable[[Host], Any]] = list(answers)
        self.asked: list[str] = []
        self.questions: list[dict] = []  # the same questions, as the plugin sent them
        self.read: list[str] = []  # what the user had read when each question came
        self.bars: list[dict] = []
        self.rows: list[dict] = []
        self.text = ""  # what the user reads, in order: the output and the log
        self.answer: dict = {}
        self.news = threading.Condition()  # notified on each text
        env = {k: v for k, v in os.environ.items() if not k.startswith("DOCK_")}
        self.p = subprocess.Popen([sys.executable, str(MAIN)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  text=True, env={**env, "DOCK_RECORD_URL": url, "TZ": "UTC"})
        self.send(id=1, method="initialize", params={"data_dir": str(data_dir)})
        self.send(id=2, method="invoke", params={"command": "record", "cwd": str(cwd), "inputs": inputs})
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def send(self, **message):
        assert self.p.stdin
        self.p.stdin.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
        self.p.stdin.flush()

    def cancel(self):
        """Ctrl-C."""
        self.send(method="cancel", params={})

    def _serve(self):
        assert self.p.stdout
        for line in self.p.stdout:
            message = json.loads(line)
            method, params = message.get("method"), message.get("params")
            if message.get("id") == 2 and method is None:
                self.answer = message
                if self.p.stdin and not self.p.stdin.closed:  # a test closes it when dock is to go away
                    self.send(id=3, method="shutdown", params={})
            elif method == "output":
                self.text += params["text"]
            elif method == "log":
                with self.news:
                    self.text += params["message"] + "\n"
                    self.news.notify_all()
            elif method == "bar":
                self.bars.append(params)
            elif method == "rows":
                self.rows.append(params)
            elif method == "prompt_user":
                self._ask(message["id"], params)

    def until_said(self, words: str):
        with self.news:
            assert self.news.wait_for(lambda: words in self.text, 20), f"not said: {words}; it said: {self.text}"

    def _ask(self, question: str, params: dict):
        self.asked.append(params["prompt"])
        self.questions.append(params)
        self.read.append(self.text)
        reply: Any = self.answers.pop(0) if self.answers else "no answer left"
        if callable(reply):
            reply = reply(self)
        if reply is not SILENT:
            self.send(id=question, result={"eof": True} if reply is EOF else {"text": reply})

    def wait(self) -> Host:
        """Until the command has ended."""
        self._thread.join(30)
        if self._thread.is_alive():
            self.p.kill()
            raise AssertionError(f"the command did not end; it said: {self.text}")
        self.p.wait(10)
        assert not self.answers, f"the command asked fewer questions than expected; it said: {self.text}"
        return self

    @property
    def exit_code(self) -> int:
        """As dock's own: 130 after Ctrl-C, 2 for wrong usage."""
        if "error" in self.answer:
            return {-32800: 130, -32602: 2}[self.answer["error"]["code"]]
        return self.answer["result"]["exit_code"]

    @property
    def outputs(self) -> dict:
        return self.answer["result"]["outputs"]
