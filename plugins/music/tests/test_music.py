"""The music plugin driven over its stdio protocol, against a local stand-in for the host music server."""

import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

MUSIC = Path(__file__).resolve().parent.parent / "src" / "main.py"
RATE = 32000


def audio_line(seconds=30.2, seed=7, rate=RATE, raw=None, b64=None) -> dict:
    pcm = raw if raw is not None else b"\x01\x00" * int(seconds * RATE)
    return {"audio": b64 if b64 is not None else base64.b64encode(pcm).decode(), "sample_rate": rate, "seed": seed}


STEPS = [{"step": n, "steps": 3} for n in (1, 2, 3)]


class Server:
    """A local HTTP server answering POST /generate with NDJSON `lines` (`lead` waits first, `hold` keeps it open)."""

    def __init__(self, lines=(), lead=0.0, hold=False):
        self.requests: list[dict] = []
        self.closed = threading.Event()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                size = int(self.headers.get("Content-Length", 0))
                outer.requests.append({"path": self.path, "body": json.loads(self.rfile.read(size))})
                try:
                    time.sleep(lead)
                    self.send_response(200)
                    self.send_header("Connection", "close")
                    self.end_headers()
                    for line in lines:
                        self.wfile.write(json.dumps(line).encode() + b"\n")
                        self.wfile.flush()
                    if hold:
                        self.connection.settimeout(10)
                        try:
                            if self.connection.recv(1) == b"":
                                outer.closed.set()
                        except TimeoutError:
                            pass
                except OSError:
                    outer.closed.set()

            def log_message(self, format, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class Music(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="dock-music-")).resolve()
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.servers: list[Server] = []

    def tearDown(self):
        for s in self.servers:
            s.close()

    def server(self, *a, **kw) -> Server:
        s = Server(*a, **kw)
        self.servers.append(s)
        return s

    def start(self, url):
        env = {**os.environ, "DOCK_MUSIC_URL": url}
        return subprocess.Popen([sys.executable, str(MUSIC)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, env=env)

    @staticmethod
    def send(p, **msg):
        p.stdin.write(json.dumps({"jsonrpc": "2.0", **msg}) + "\n")
        p.stdin.flush()

    @staticmethod
    def collect(p, timeout=30):
        lines = []
        for line in p.stdout:
            lines.append(line)
            if line.startswith("{") and json.loads(line).get("id") == 3:
                break
        rest, _ = p.communicate(timeout=timeout)
        return [json.loads(x) for x in "".join(lines).splitlines() + rest.splitlines() if x.startswith("{")]

    def begin(self, url, inputs=None):
        p = self.start(url)
        self.send(p, id=1, method="initialize", params={})
        inputs = {"prompt": "calm piano"} if inputs is None else inputs
        self.send(p, id=2, method="invoke", params={"command": "music", "args": [], "cwd": str(self.dir),
                                                    "inputs": inputs})
        return p

    def finish(self, p):
        self.send(p, id=3, method="shutdown", params={})
        msgs = self.collect(p)
        return next(m for m in msgs if m.get("id") == 2), [m for m in msgs if "method" in m]

    def invoke(self, url, inputs=None):
        return self.finish(self.begin(url, inputs))

    @staticmethod
    def said(notes, level="error"):
        return " ".join(n["params"]["message"] for n in notes if n["method"] == "log" and n["params"]["level"] == level)

    def files(self):
        return sorted(p.name for p in self.dir.iterdir())

    def test_server_longer_than_asked_is_cut_to_exact_length_in_a_16_bit_mono_wav(self):
        s = self.server(STEPS + [audio_line(30.2)])
        answer, notes = self.invoke(s.url, {"prompt": "calm piano", "seconds": 30, "seed": 7})
        self.assertEqual(self.files(), ["calm-piano.wav"])
        self.assertEqual(answer["result"], {"exit_code": 0, "outputs": {"file": str(self.dir / "calm-piano.wav"),
                                                                        "seconds": 30, "seed": 7}})
        with wave.open(str(self.dir / "calm-piano.wav")) as w:
            self.assertEqual((w.getnchannels(), w.getsampwidth(), w.getframerate()), (1, 2, RATE))
            self.assertEqual(w.getnframes(), 30 * RATE)
        self.assertEqual(s.requests[0]["path"], "/generate")
        self.assertEqual(s.requests[0]["body"], {"prompt": "calm piano", "seconds": 30, "seed": 7})
        self.assertIn("seed 7", self.said(notes, "info"))

    def test_bad_inputs_are_refused_before_any_request(self):
        s = self.server([audio_line()])
        cases = {
            "seconds 0": {"seconds": 0},
            "seconds 91": {"seconds": 91},
            "seconds bool": {"seconds": True},
            "seed negative": {"seed": -1},
            "empty prompt": {"prompt": "  "},
            "long prompt": {"prompt": "x" * 501},
            "mp3 output": {"output": "x.mp3"},
            "folder output": {"output": "a/x.wav"},
            "empty stem": {"output": ".wav"},
        }
        for label, over in cases.items():
            with self.subTest(label):
                answer, _ = self.invoke(s.url, {"prompt": "calm piano", **over})
                self.assertEqual(answer["result"], {"exit_code": 1})
        self.assertEqual(s.requests, [])
        self.assertEqual(self.files(), [])

    def test_default_name_comes_from_the_prompt_and_takes_the_next_free_name(self):
        (self.dir / "calm-piano.wav").write_bytes(b"mine")
        s = self.server([audio_line(2)])
        answer, _ = self.invoke(s.url, {"prompt": "Calm Piano!", "seconds": 2})
        self.assertEqual(self.files(), ["calm-piano-2.wav", "calm-piano.wav"])
        self.assertEqual((self.dir / "calm-piano.wav").read_bytes(), b"mine")
        self.assertEqual(answer["result"]["outputs"]["file"], str(self.dir / "calm-piano-2.wav"))

    def test_broken_answers_are_exit_1_and_leave_no_file(self):
        cases = {
            "bad rate": audio_line(2, rate=24000),
            "odd byte length": audio_line(raw=b"\x00" * (2 * RATE * 2 + 1)),
            "bad base64": audio_line(b64="!!!not base64"),
            "under one second": audio_line(0.5),
            "shorter than asked": audio_line(1.9),
            "json string line": "audio",
            "missing keys": {"audio": base64.b64encode(b"\x00" * 4 * RATE).decode()},
            "wrong types": {"audio": 5, "sample_rate": "x", "seed": None},
            "error line": {"error": "out of memory"},
        }
        for label, line in cases.items():
            with self.subTest(label):
                answer, _ = self.invoke(self.server([line]).url, {"prompt": "x", "seconds": 2})
                self.assertEqual(answer["result"], {"exit_code": 1})
                self.assertEqual(self.files(), [])

    def test_a_step_zero_line_before_the_work_is_accepted(self):
        s = self.server([{"step": 0, "steps": 1}, audio_line(2)])
        answer, _ = self.invoke(s.url, {"prompt": "x", "seconds": 2})
        self.assertEqual(answer["result"]["exit_code"], 0)

    def test_progress_lines_drive_the_bar(self):
        s = self.server(STEPS + [audio_line(2)])
        p = self.begin(s.url, {"prompt": "x", "seconds": 2})
        self.send(p, id=3, method="shutdown", params={})
        raw = self.collect(p)
        text = json.dumps(raw)
        for pct in ("33.3", "66.6", "100"):
            self.assertIn(pct, text)

    def test_cancel_before_the_result_arrives_leaves_no_file(self):
        s = self.server([audio_line(2)], lead=0.4, hold=True)
        p = self.begin(s.url, {"prompt": "x", "seconds": 2})
        for _ in range(200):
            if s.requests:
                break
            time.sleep(0.05)
        self.send(p, method="cancel", params={})
        answer, _ = self.finish(p)
        self.assertEqual(answer["error"]["code"], -32800)
        self.assertEqual(self.files(), [])

    def test_unreachable_server_hint_names_the_music_server_and_url(self):
        dead = Server()
        url = dead.url
        dead.close()
        answer, notes = self.invoke(url)
        self.assertEqual(answer["result"], {"exit_code": 1})
        said = self.said(notes)
        self.assertIn("music server not reachable", said)
        self.assertIn(url.removeprefix("http://"), said)
        self.assertIn("dock music", said)
        self.assertEqual(self.files(), [])


if __name__ == "__main__":
    unittest.main()
