"""A driver that runs main.py over stdio (no Docker), and the cancel reset. Adapted from plugins/subtitle."""

import base64
import json
import os
import re
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from plugkit import cancel

MAIN = Path(__file__).resolve().parent.parent / "src" / "main.py"


@pytest.fixture(autouse=True)
def reset_cancel():
    cancel.cancelled.clear()


@dataclass
class Result:
    answer: dict
    logs: list = field(default_factory=list)

    @property
    def code(self):
        return self.answer.get("result", {}).get("exit_code")

    @property
    def error_code(self):
        return self.answer.get("error", {}).get("code")

    def said(self, level=None):
        return [m for lv, m in self.logs if level in (None, lv)]


def invoke(inputs, in_dir, out_dir, env=None):
    """Runs one dub invoke in a fresh main.py process and returns its Result."""
    p = subprocess.Popen([sys.executable, str(MAIN)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                         env={**os.environ, **(env or {})}, cwd=str(out_dir))
    timer = threading.Timer(60, p.kill)
    timer.start()
    assert p.stdin and p.stdout
    for msg in ({"id": 1, "method": "initialize", "params": {}},
                {"id": 2, "method": "invoke", "params": {"command": "dub", "inputs": inputs, "cwd": str(out_dir),
                                                          "in_dir": str(in_dir)}},
                {"id": 3, "method": "shutdown", "params": {}}):
        p.stdin.write(json.dumps({"jsonrpc": "2.0", **msg}) + "\n")
    p.stdin.flush()
    lines = [json.loads(line) for line in p.stdout]
    p.wait()
    timer.cancel()
    answer = next(m for m in lines if m.get("id") == 2 and "method" not in m)
    logs = [(m["params"]["level"], m["params"]["message"]) for m in lines if m.get("method") == "log"]
    return Result(answer, logs)


@pytest.fixture
def dub(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    (tmp_path / "talk.mp4").write_bytes(b"x")

    def run(inputs):
        return invoke({"video": "talk.mp4", **inputs}, tmp_path, out)

    return run


# --- fakes and a host for the full dub command (adapted from plugins/podcast and plugins/transcribe tests) ---


RATE = 24000


def pcm(seconds):
    """`seconds` of near-silent 16-bit mono PCM at the narrate rate."""
    return bytes([1]) * (2 * int(seconds * RATE))


class FakeServer:
    """A local HTTP thread. `answer(path, body)` returns (status, JSON object); each request is recorded in
    `requests` as (path, body). With `block` set a request waits on `gate` and sets `blocked` first."""

    def __init__(self, answer, health=None):
        self.requests: list[tuple[str, bytes]] = []
        self.health = health
        self.gate, self.blocked, self.block = threading.Event(), threading.Event(), False
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                data = json.dumps(outer.health).encode()
                self.send_response(200 if self.path == "/health" and outer.health is not None else 404)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(data)

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                outer.requests.append((self.path, body))
                if outer.block:
                    outer.blocked.set()
                    outer.gate.wait(10)
                status, obj = answer(self.path, body)
                data = json.dumps(obj).encode()
                try:
                    self.send_response(status)
                    self.send_header("Content-Length", str(len(data)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(data)
                except OSError:
                    pass

            def log_message(self, format, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()

    def close(self):
        self.gate.set()
        self.server.shutdown()
        self.server.server_close()


def whisper_server(segments, language="en"):
    return FakeServer(lambda path, body: (200, {"language": language, "segments": segments}))


ALL_LANGS = {"en": ["af_heart"], "es": ["ef_dora"], "fr": ["ff_siwis"], "it": ["if_sara"], "pt": ["pf_dora"],
             "hi": ["hf_alpha"], "zh": ["zf_xiaobei"]}


def narrate_server(seconds=(0.5,), offers=tuple(ALL_LANGS)):
    """/speak answers PCM of `seconds[i]` for request i (the last repeats); GET /health offers the languages `offers`."""
    state = {"n": 0}

    def answer(path, body):
        state["n"] += 1
        audio = pcm(seconds[min(state["n"], len(seconds)) - 1])
        return 200, {"audio": base64.b64encode(audio).decode(), "sample_rate": RATE}

    return FakeServer(answer, {"ok": True, "languages": {c: ALL_LANGS[c] for c in offers}})


def wait_until(predicate, timeout=10):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.01)
    return False


class Host:
    """Runs main.py over stdio like the dock host: answers llm.chat by numbering each asked line ("n: ES text") and
    keeps every other message."""

    def __init__(self, tmp_path, whisper, narrate):
        self.whisper, self.narrate = whisper, narrate
        self.cwd, self.inn, self.tmp = tmp_path / "out", tmp_path / "in", tmp_path / "tmp"
        for d in (self.cwd, self.inn, self.tmp):
            d.mkdir(exist_ok=True)
        self.llm: list[dict] = []
        self.msgs: list[dict] = []
        self.cond, self.lock = threading.Condition(), threading.Lock()
        self.env = {**{k: v for k, v in os.environ.items() if not k.startswith("DOCK_")}, "TMPDIR": str(self.tmp),
                    "DOCK_TRANSCRIBE_URL": whisper.url, "DOCK_NARRATE_URL": narrate.url}

    def send(self, **msg):
        with self.lock:
            assert self.p.stdin
            try:
                self.p.stdin.write(json.dumps({"jsonrpc": "2.0", **msg}) + "\n")
                self.p.stdin.flush()
            except OSError:
                pass

    def pump(self):
        assert self.p.stdout
        for line in self.p.stdout:
            msg = json.loads(line)
            if msg.get("method") == "llm.chat":
                self.llm.append(msg["params"])
                lines = re.search(r"<lines>\n(.*?)\n</lines>", msg["params"]["text"], re.S)
                assert lines
                reply = "\n".join(re.sub(r"^(\d+): ", r"\1: ES ", ln) for ln in lines.group(1).splitlines())
                self.send(id=msg["id"], result={"content": reply, "done_reason": "stop", "prompt_tokens": 1,
                                                "answer_tokens": 1})
                continue
            with self.cond:
                self.msgs.append(msg)
                self.cond.notify_all()
        with self.cond:
            self.msgs.append({"eof": True})
            self.cond.notify_all()

    def start(self, inputs):
        self.p = subprocess.Popen([sys.executable, str(MAIN)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, text=True, env=self.env, cwd=str(self.cwd))
        threading.Thread(target=self.pump, daemon=True).start()
        self.send(id=1, method="initialize", params={})
        self.send(id=2, method="invoke", params={"command": "dub", "cwd": str(self.cwd), "in_dir": str(self.inn),
                                                 "inputs": inputs})

    def answer(self):
        def found():
            return next((m for m in self.msgs if m.get("id") == 2 or m.get("eof")), None)

        with self.cond:
            assert self.cond.wait_for(found, 60), "no answer"
            return found()

    def finish(self):
        self.send(id=3, method="shutdown", params={})
        self.p.communicate(timeout=60)

    def run(self, inputs):
        self.start(inputs)
        answer = self.answer()
        self.finish()
        return answer

    def logs(self, level=None):
        with self.cond:
            return [m["params"]["message"] for m in self.msgs
                    if m.get("method") == "log" and level in (None, m["params"]["level"])]

    def bars(self):
        with self.cond:
            return [m["params"]["percent"] for m in self.msgs if m.get("method") == "bar"]

    def files(self):
        return sorted(p.name for p in self.cwd.iterdir())

    def temp_left(self):
        return sorted(p.name for p in self.tmp.iterdir())


@pytest.fixture
def servers():
    made: list[FakeServer] = []

    def add(server):
        made.append(server)
        return server

    yield add
    for s in made:
        s.close()


@pytest.fixture
def host(tmp_path, servers):
    """host(segments, narrate_seconds, language) -> a Host wired to fresh fake servers (as .whisper and .narrate)."""
    hosts: list[Host] = []

    def build(segments=((0.2, 1.2, "hello there"), (1.5, 2.5, "how are you")), seconds=(0.5,), language="en",
              offers=tuple(ALL_LANGS)):
        whisper, narrate = servers(whisper_server([{"start": a, "end": b, "text": t} for a, b, t in segments], language)), \
            servers(narrate_server(seconds, offers))
        h = Host(tmp_path, whisper, narrate)
        hosts.append(h)
        return h

    yield build
    for h in hosts:
        if getattr(h, "p", None):
            h.p.kill()
            h.p.wait()
