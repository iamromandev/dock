"""Running ffmpeg: a stderr tail for error messages, a clean stop. Adapted from plugins/denoise."""

import collections
import io
import subprocess
import threading
from typing import IO, cast

from media.probe import last_line
from plugkit.cancel import Failure

STDERR_LINES = 40
TERMINATE_GRACE = 1.0  # seconds between terminate and kill
PROTOCOLS = ["-protocol_whitelist", "file,pipe"]  # a crafted playlist cannot reach the network


class Tail:
    """Drains a process's stderr on a thread, keeping the last lines."""

    def __init__(self, stream):
        self.lines: collections.deque = collections.deque(maxlen=STDERR_LINES)
        self.thread = threading.Thread(
            target=lambda: [self.lines.append(line) for line in stream], daemon=True
        )
        self.thread.start()

    def last(self):
        self.thread.join(1)
        return last_line("".join(self.lines))


def spawn(cmd, call, **kw):
    """Starts ffmpeg `cmd`, registered with the call so a cancel kills it; returns (process, stderr tail)."""
    try:
        proc = subprocess.Popen(cmd, stderr=subprocess.PIPE, **kw)
    except OSError as e:
        raise Failure(f"lipsync: cannot run ffmpeg: {e.strerror or e}") from None
    call.track(proc)
    stderr = cast("IO[bytes]", proc.stderr)  # the pipes are bytes: no text mode is ever passed in **kw
    tail = Tail(io.TextIOWrapper(stderr, errors="replace"))
    return proc, tail


def stop(proc):
    """Terminate, then kill after TERMINATE_GRACE seconds."""
    if proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(TERMINATE_GRACE)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
    except OSError:
        pass


def failed(tail, code):
    return Failure(f"lipsync: ffmpeg failed: {tail.last() or f'exit code {code}'}")
