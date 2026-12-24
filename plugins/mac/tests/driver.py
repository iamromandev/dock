"""Runs src/main.py over stdio as the dock host does, and answers its questions."""

import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from text import units

MAIN = Path(__file__).resolve().parent.parent / "src" / "main.py"
EOF = object()  # the answer of a user whose input has ended
LOST = 0  # a status of the stand-in: the connection ends without an answer


class StandIn(HTTPServer):
    """A helper that gives its answers (status, JSON) in order and keeps what it was asked. An answer with a third
    value is its last one: from then on nothing listens any more."""

    def __init__(self):
        super().__init__(("127.0.0.1", 0), _Handler)
        self.url = f"http://127.0.0.1:{self.server_port}"
        self.answers: list[tuple] = []
        self.asked: list[tuple[str, str | None, dict]] = []
        self._thread = threading.Thread(target=self.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        self._thread.start()

    def close(self):
        self.shutdown()
        self.server_close()


class _Handler(BaseHTTPRequestHandler):
    server: StandIn

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.asked.append((self.path, self.headers["X-Dock-Token"], body))
        status, answer, *last = self.server.answers.pop(0)
        if last:
            self.server.socket.close()  # before the answer, so that the next request surely finds nobody
        if status == LOST:
            return
        data = json.dumps(answer).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format, *args):
        pass


class Host:
    """One run of `dock mac`. `answers` are the lines the user types, in order; a callable is called first and gives
    the line. A dict is not a line but the host's whole answer, such as {"error": ...}. A question with no answer left
    fails the test. An `old_host` does not know the question `pick`."""

    def __init__(self, url: str, data_dir: Path, inputs: dict, answers=(), cwd: Path | None = None,
                 old_host: bool = False):
        self.answers = list(answers)
        self.old_host = old_host
        self.asked: list[str] = []
        self.questions: list[dict] = []  # the same questions, as the plugin sent them
        self.read: list[str] = []  # what the user had read when each question came
        self.bars: list[str] = []  # the messages of the progress bar
        self.text = ""  # what the user reads, in order: the output and the log
        self.answer: dict = {}
        env = {k: v for k, v in os.environ.items() if not k.startswith("DOCK_")}
        self.p = subprocess.Popen([sys.executable, str(MAIN)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  text=True, env={**env, "DOCK_MAC_URL": url})
        self.send(id=1, method="initialize", params={"data_dir": str(data_dir)})
        self.send(id=2, method="invoke", params={"command": "mac", "cwd": str(cwd or data_dir), "inputs": inputs})
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def send(self, **message):
        assert self.p.stdin
        self.p.stdin.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
        self.p.stdin.flush()

    def _serve(self):
        assert self.p.stdout
        for line in self.p.stdout:
            message = json.loads(line)
            method, params = message.get("method"), message.get("params")
            if message.get("id") == 2 and method is None:
                self.answer = message
                self.send(id=3, method="shutdown", params={})
            elif method == "output":
                self.text += params["text"]
            elif method == "log":
                self.text += params["message"] + "\n"
            elif method == "bar":
                self.bars.append(params["message"])
            elif method == "prompt_user":
                self.send(id=message["id"], **self._ask(params["prompt"], params, lambda line: {"text": line}))
            elif method == "pick":
                self.send(id=message["id"], **self._pick(params))

    def _ask(self, question: str, params: dict, result) -> dict:
        """The answer to a question, `result` making it from the line the user types."""
        self.asked.append(question)
        self.questions.append(params)
        self.read.append(self.text)
        reply = self.answers.pop(0) if self.answers else "no answer left"
        if callable(reply):
            reply = reply()
        if isinstance(reply, dict):
            return reply
        return {"result": {"eof": True} if reply is EOF else result(reply)}

    def _pick(self, params: dict) -> dict:
        """The user types keys (1,3), all, none, or nothing for the ticked rows. Unlike dock, this passes wrong keys
        on. Like dock's terminal, it does not ask when no row can be chosen."""
        if self.old_host:
            return {"error": {"code": -32601, "message": "unknown method pick"}}
        rows = params["rows"]
        free = [r["key"] for r in rows if "blocked" not in r]
        ticked = [r["key"] for r in rows if r.get("ticked")]
        shown = "\n".join("  ".join([r["key"], r["group"], units.size(r["size"]), r.get("blocked", ""), *r["cells"]])
                          for r in rows)
        self.text += shown + "\n"
        if not free:
            return {"result": {"keys": []}}
        known = {"": ticked, "all": free, "none": []}
        return self._ask(shown, params, lambda line: {"keys": known.get(line, line.split(","))})

    def wait(self) -> Host:
        """Until the command has ended."""
        self._thread.join(60)
        if self._thread.is_alive():
            self.p.kill()
            raise AssertionError("the command did not end")
        self.p.wait(10)
        assert not self.answers, "the command asked fewer questions than expected"
        return self

    @property
    def exit_code(self) -> int:
        return self.answer["result"]["exit_code"]

    @property
    def outputs(self) -> dict:
        return self.answer["result"]["outputs"]
