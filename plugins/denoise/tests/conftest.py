"""A driver that runs main.py over stdio like the dock host (no Docker) against a stand-in denoise server."""

import json
import os
import shutil
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

import level

MAIN = Path(__file__).resolve().parent.parent / "src" / "main.py"
HAVE_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None
needs_ffmpeg = pytest.mark.skipif(not HAVE_FFMPEG, reason="ffmpeg and ffprobe are not on PATH")


def ff(*args):
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", *args], check=True, stdin=subprocess.DEVNULL)


def make_audio(path, seconds=6, channels=1, rate=44100, volume=0.2):
    """A quiet sine tone (about -21 LUFS, so both -16 and -14 need a gain the peak allows)."""
    layout = "mono" if channels == 1 else "stereo"
    ff("-f", "lavfi", "-i", f"sine=f=440:d={seconds}:r={rate}", "-af", f"volume={volume},aformat=channel_layouts={layout}",
       str(path))


def make_video(path, with_audio=True, audio_tracks=1, subtitle=False, audio_offset=0.0, seconds=3, more_inputs=(), extra=()):
    """`seconds` of 32x32 video; `audio_tracks` sine tracks starting `audio_offset` s late; `subtitle` adds one SRT line
    (mkv only). The codecs follow the extension (webm: VP8 and Opus). `more_inputs` are further ffmpeg input arguments
    (numbered after the audio ones, before the subtitle); `extra` goes before the output (maps, tags, dispositions)."""
    path = Path(path)
    inputs = ["-f", "lavfi", "-i", f"color=size=32x32:rate=1:duration={seconds}"]
    maps = ["-map", "0:v"]
    if with_audio:
        for n in range(audio_tracks):
            if audio_offset:
                inputs += ["-itsoffset", str(audio_offset)]
            inputs += ["-f", "lavfi", "-i", f"sine=f={440 + 100 * n}:d={seconds}"]
            maps += ["-map", f"{n + 1}:a"]
    if subtitle:
        srt = path.with_name(path.name + ".srt")
        srt.write_text("1\n00:00:00,000 --> 00:00:02,000\nhello\n")
        maps += ["-map", f"{len(inputs) // 4}:s"]
        inputs += ["-i", str(srt)]
    inputs += list(more_inputs)
    web = path.suffix == ".webm"
    codecs = ["-c:v", "libvpx" if web else "libx264", "-c:a", "libopus" if web else "aac"]
    if not web:
        codecs += ["-preset", "ultrafast"]
    if subtitle:
        codecs += ["-c:s", "srt"]
    ff(*inputs, *maps, *codecs, *extra, str(path))


def stream_start(path, kind):
    """start_time in seconds of the first stream of `kind` ("v" or "a")."""
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", f"{kind}:0", "-show_entries", "stream=start_time",
                          "-of", "json", str(path)], capture_output=True, text=True, check=True).stdout
    return float(json.loads(out)["streams"][0]["start_time"])


def stream_info(path, select):
    """(tags, disposition) of the first stream matching the ffprobe specifier `select`."""
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", select, "-show_streams", "-of", "json", str(path)],
                         capture_output=True, text=True, check=True).stdout
    s = json.loads(out)["streams"][0]
    return s.get("tags", {}), s["disposition"]


def chapter_titles(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_chapters", "-of", "json", str(path)], capture_output=True,
                         text=True, check=True).stdout
    return [c["tags"]["title"] for c in json.loads(out)["chapters"]]


def streams(path):
    """(codec_type, codec_name) of every stream of the file."""
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,codec_name", "-of", "json",
                          str(path)], capture_output=True, text=True, check=True).stdout
    return [(s["codec_type"], s["codec_name"]) for s in json.loads(out)["streams"]]


def video_packets(path):
    """The packets of all video streams, as framemd5 lines (time, size and checksum of each)."""
    r = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(path), "-map", "0:v", "-c", "copy", "-f",
                        "framemd5", "-"], capture_output=True, text=True, check=True)
    return [line for line in r.stdout.splitlines() if not line.startswith("#")]


def probe(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
                          "stream=channels,sample_rate,codec_name:format=duration", "-of", "json", str(path)],
                         capture_output=True, text=True, check=True).stdout
    data = json.loads(out)
    stream = data["streams"][0]
    return int(stream["channels"]), int(stream["sample_rate"]), stream["codec_name"], float(data["format"]["duration"])


def loudness(path):
    """Integrated loudness of a file in LUFS."""
    r = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-i", str(path), "-af", "loudnorm=print_format=json",
                        "-f", "null", "-"], capture_output=True, text=True, check=True)
    return level.parse(r.stderr).input_i


class FakeServer:
    """A local denoise server. It echoes the WAV it gets; `fail_from` is the number of the request (1-based) from which
    it answers 500. Every request body is kept in `bodies`."""

    def __init__(self, fail_from=None):
        self.bodies: list[bytes] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                outer.bodies.append(body)
                bad = fail_from is not None and len(outer.bodies) >= fail_from
                data = json.dumps({"error": "engine broke"}).encode() if bad else body
                try:
                    self.send_response(500 if bad else 200)
                    self.send_header("Content-Type", "application/json" if bad else "audio/wav")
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
        self.server.shutdown()
        self.server.server_close()


class Host:
    """Runs main.py over stdio like the dock host and keeps every message it sends."""

    def __init__(self, tmp_path, url, server=None):
        self.server: FakeServer | None = server
        self.cwd, self.inn, self.tmp = tmp_path / "out", tmp_path / "in", tmp_path / "tmp"
        for d in (self.cwd, self.inn, self.tmp):
            d.mkdir(exist_ok=True)
        self.msgs: list[dict] = []
        self.cond = threading.Condition()
        self.env = {**{k: v for k, v in os.environ.items() if not k.startswith("DOCK_")}, "TMPDIR": str(self.tmp),
                    "DOCK_DENOISE_URL": url}

    def send(self, **msg):
        assert self.p.stdin
        try:
            self.p.stdin.write(json.dumps({"jsonrpc": "2.0", **msg}) + "\n")
            self.p.stdin.flush()
        except OSError:
            pass

    def pump(self):
        assert self.p.stdout
        for line in self.p.stdout:
            with self.cond:
                self.msgs.append(json.loads(line))
                self.cond.notify_all()
        with self.cond:
            self.msgs.append({"eof": True})
            self.cond.notify_all()

    def run(self, inputs):
        self.msgs.clear()
        self.p = subprocess.Popen([sys.executable, str(MAIN)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, text=True, env=self.env, cwd=str(self.cwd))
        pump = threading.Thread(target=self.pump, daemon=True)
        pump.start()
        self.send(id=1, method="initialize", params={})
        self.send(id=2, method="invoke", params={"command": "denoise", "cwd": str(self.cwd), "in_dir": str(self.inn),
                                                 "inputs": inputs})

        def found():
            return next((m for m in self.msgs if m.get("id") == 2 or m.get("eof")), None)

        with self.cond:
            assert self.cond.wait_for(found, 120), "no answer"
            answer = found()
        self.send(id=3, method="shutdown", params={})
        self.p.communicate(timeout=60)
        pump.join(10)  # its end-of-file message must not leak into the next run
        self.answer = answer
        return answer

    def logs(self, level=None):
        with self.cond:
            return [m["params"]["message"] for m in self.msgs
                    if m.get("method") == "log" and level in (None, m["params"]["level"])]

    def said(self):
        """What the command told as errors: log lines and the message of an error answer."""
        refused = (self.answer.get("error") or {}).get("message", "")
        return " ".join([*self.logs("error"), refused])

    def files(self):
        return sorted(p.name for p in self.cwd.iterdir())

    def leftovers(self):
        return sorted(p.name for p in self.tmp.iterdir())


@pytest.fixture
def servers():
    made: list[FakeServer] = []

    def add(**kw):
        made.append(FakeServer(**kw))
        return made[-1]

    yield add
    for s in made:
        s.close()


@pytest.fixture
def host(tmp_path, servers):
    """host(fail_from=None) -> a Host wired to a fresh stand-in server (as .server)."""
    hosts: list[Host] = []

    def build(fail_from=None, url=None):
        server = servers(fail_from=fail_from)
        h = Host(tmp_path, url or server.url, server)
        hosts.append(h)
        return h

    yield build
    for h in hosts:
        if getattr(h, "p", None):
            h.p.kill()
            h.p.wait()
