"""What the tests share: fake `ffmpeg`, `ffprobe`, `system_profiler` and `caffeinate`, the real ffmpeg behind a wrapper,
and a clock that is moved by hand. Nothing here or in a test ever opens a microphone."""

import http.client
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from programs import Programs

NOW = time.mktime((2026, 12, 26, 14, 32, 5, 0, 0, -1))  # the local time at which the tests start a recording
DAY = 86400
USB, BUILT_IN = "AppleUSBAudioEngine:C-Media:USB [2]:14100000:1", "BuiltInMicrophoneDevice"

DEVICES = f"""\
[AVFoundation indev @ 0x75db404180] AVFoundation video devices:
[AVFoundation indev @ 0x75db404180] [0] FaceTime HD Camera  [uid:3F45E80A-0176-46F7]
[AVFoundation indev @ 0x75db404180] [1] Capture screen 0
[AVFoundation indev @ 0x75db404180] AVFoundation audio devices:
[AVFoundation indev @ 0x75db404180] [0] USB [desk]: Mic  [uid:{USB}]
[AVFoundation indev @ 0x75db404180] [1] MacBook Pro Microphone  [uid:{BUILT_IN}]
[AVFoundation indev @ 0x75db404180] [2] Old Mic
[in#0 @ 0x75db410000] Error opening input: Input/output error
Error opening input file .
Error opening input files: Input/output error
"""
PROFILE = json.dumps({"SPAudioDataType": [{"_items": [
    {"_name": "MacBook Pro Speakers", "coreaudio_default_audio_output_device": "spaudio_yes"},
    {"_name": "USB [desk]: Mic", "coreaudio_device_input": 1},
    {"_name": "MacBook Pro Microphone", "coreaudio_default_audio_input_device": "spaudio_yes"},
]}]})

FFMPEG = r"""
import json, os, signal, sys, time
here, args = os.path.dirname(os.path.abspath(__file__)), sys.argv[1:]
plan = json.load(open(here + "/plan.json"))
with open(here + "/calls", "a") as f:
    f.write(json.dumps([os.getpid(), *args]) + "\n")
def wait_for(name, seconds):
    if seconds:
        open(here + "/holding", "w").close()
    end = time.monotonic() + seconds
    while time.monotonic() < end and not os.path.exists(here + "/" + name):
        time.sleep(0.01)
def late(*args):
    wait_for("go", 2.5)
    sys.stdout.buffer.write(box(b"moof") + box(b"mdat", b"x" * 100))
    sys.stdout.buffer.flush()
    os._exit(255)
if "-list_devices" in args:
    sys.stderr.write(open(here + "/devices").read())
    sys.exit(1)
if "copy" in args:
    data = open(args[args.index("-i") + 1].removeprefix("file:"), "rb").read()
    for link, target in plan["swap"]:
        if os.path.lexists(link):
            os.unlink(link)
        os.symlink(target, link)
    wait_for("go", plan["hold"])
    data = data[:plan["cut"]]
    open(args[-1].removeprefix("file:"), "wb").write(data)
    sys.exit(plan["repack"])
box = lambda kind, data=b"": (len(data) + 8).to_bytes(4, "big") + kind + data
signal.signal(signal.SIGINT, late if plan["late"] else signal.SIG_IGN if plan["deaf"] else lambda *a: os._exit(255))
sys.stdout.buffer.write(box(b"ftyp", b"iso5") + box(b"moov"))
sys.stdout.buffer.flush()
for peak in plan["peaks"]:
    sys.stdout.buffer.write(box(b"moof") + box(b"mdat", b"x" * 100))
    sys.stdout.buffer.flush()
    sys.stderr.write(f"frame:0    pts:0       pts_time:0\nlavfi.astats.Overall.Peak_level={peak}\n")
    sys.stderr.flush()
while plan["code"] is None:
    signal.pause()
sys.stderr.write("[avfoundation] USB [desk]: Mic failed\n")
sys.exit(plan["code"])
"""
FFPROBE = r"""
import sys
pieces = open(sys.argv[-1].removeprefix("file:"), "rb").read().count(b"mdat")
print(f"{pieces}.000000" if pieces else "N/A")
"""


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def until(check, timeout=20.0):
    """Waits for something another thread or process does; fails when it has not happened after `timeout`."""
    end = time.monotonic() + timeout
    while not (found := check()):
        assert time.monotonic() < end, "it never happened"
        threading.Event().wait(0.01)
    return found


def running(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def script(path: Path, text: str) -> str:
    path.write_text(text)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return str(path)


def mode(path: Path) -> int:
    return stat.S_IMODE(path.lstat().st_mode)


class Fakes:
    """A folder of fake programs. `plan` says how the next recording goes: its peaks, then the exit code (None: it goes
    on until it is stopped), `deaf` when SIGINT does nothing, `late` when it brings one more piece once the file `go` is
    there. For a repack: its exit code, how many bytes it makes at most (`cut`), how many seconds it waits for `go`
    (`hold`; there is a file `holding` when it does), and the links that an attacker puts in place meanwhile (`swap`)."""

    def __init__(self, folder: Path):
        folder.mkdir()
        self.folder, self.calls, self.devices = folder, folder / "calls", folder / "devices"
        self.awake = folder / "awake"
        self.devices.write_text(DEVICES)
        self.calls.write_text("")
        self.awake.write_text("")
        self.guards = folder / "guards"
        self.guards.write_text("")
        self.plan()
        python = f"#!{sys.executable} -IS\n"
        script(folder / "ffmpeg", python + FFMPEG)
        script(folder / "ffprobe", python + FFPROBE)
        self.profile = folder / "profile"
        self.profile.write_text(PROFILE)
        self.programs = Programs(
            path=str(folder),
            profiler=script(folder / "system_profiler", f"#!/bin/sh\ncat '{self.profile}'\n"),
            caffeinate=script(folder / "caffeinate", f"#!/bin/sh\necho $$ \"$@\" >> '{self.awake}'\nexec sleep 600\n"),
            shell=script(folder / "shell", f"#!/bin/sh\necho $$ >> '{self.guards}'\nexec /bin/sh \"$@\"\n"),
        )

    def plan(self, peaks=(-20.5, -21, -22), code: int | None = None, deaf=False, late=False, repack=0, cut=None,
             hold=0, swap=()):
        plan = {"peaks": [str(p) for p in peaks], "code": code, "deaf": deaf, "late": late, "repack": repack,
                "cut": cut, "hold": hold, "swap": [[str(link), str(target)] for link, target in swap]}
        (self.folder / "plan.json").write_text(json.dumps(plan))

    def recordings(self) -> list[list]:
        """The pid and arguments of every ffmpeg that was asked to record."""
        calls = [json.loads(line) for line in self.calls.read_text().splitlines()]
        return [c for c in calls if "pipe:1" in c]

    def alive(self) -> list[int]:
        """What still runs of the recorders, their guards and what keeps the Mac awake for them."""
        pids = [c[0] for c in self.recordings()] + [int(line.split()[0]) for line in self.awake.read_text().splitlines()]
        pids += map(int, self.guards.read_text().split())
        return [p for p in pids if running(p)]


def packed(name: str, seconds: int, ended: str | None, whole=True) -> dict:
    """The answer to /stop and /pack for a recording of the fake ffmpeg."""
    return {"file": f"{name}.m4a", "seconds": float(seconds), "ended": ended, "bytes": 20 + 116 * seconds, "whole": whole}


class Real:
    """The real ffmpeg and ffprobe, with the fake list of microphones: a wrapper notes the pid of each recorder."""

    def __init__(self, folder: Path):
        folder.mkdir()
        self.folder, self.pids = folder, folder / "pids"
        (folder / "devices").write_text(DEVICES)
        self.pids.write_text("")
        script(folder / "ffmpeg", f"""#!/bin/sh
case " $* " in
  *" -list_devices "*) cat '{folder}/devices' >&2; exit 1 ;;
  *" avfoundation "*) echo "a test must not open a microphone" >&2; exit 9 ;;
  *" pipe:1 "*) echo $$ >> '{self.pids}' ;;
esac
exec '{shutil.which("ffmpeg")}' "$@"
""")
        (folder / "ffprobe").symlink_to(str(shutil.which("ffprobe")))

    def pid(self) -> int:
        return int(self.pids.read_text().split()[-1])

    def programs(self, source: str) -> Programs:
        return Programs(path=str(self.folder), source=lambda index: ["-re", "-f", "lavfi", "-i", source])


def post(port: int, token: str, path: str, body: dict | bytes) -> tuple[int, dict]:
    """A POST as the container sends it."""
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    try:
        c.request("POST", path, body if isinstance(body, bytes) else json.dumps(body).encode(), {"X-Dock-Token": token})
        r = c.getresponse()
        return r.status, json.loads(r.read())
    finally:
        c.close()


class Helper:
    """The helper as a process of its own: `program` is tone.py here, or the path of serve.py. It finds the programs
    in `path`, and is gone after the `with` block."""

    def __init__(self, data: Path, program: str | Path, path: Path, *options: str, installed=False):
        self.process = subprocess.Popen(
            [sys.executable, str(Path(__file__).parent / program),
             *options,
             *([] if installed else ["--data-dir", str(data)])],
            env={"PATH": f"{path}:/usr/bin:/bin", "DOCK_SERVER_PORT": "0", "TMPDIR": tempfile.gettempdir()}, text=True, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        self.watchdog = threading.Timer(60, self.process.kill)  # a hung helper fails the test instead of stalling it
        self.watchdog.start()
        assert self.process.stdout
        self.first = self.process.stdout.readline()
        assert "http://127.0.0.1:" in self.first, self.first
        self.port, self.token = int(self.first.rsplit(":", 1)[1]), (data / "token").read_text()

    def ask(self, path: str, body: dict) -> tuple[int, dict]:
        return post(self.port, self.token, path, body)

    def end(self, sign=signal.SIGTERM) -> str:
        """Ends it as dock does, and gives what it printed after its first line."""
        self.process.send_signal(sign)
        return self.process.communicate(timeout=20)[0]

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.watchdog.cancel()
        self.end()
