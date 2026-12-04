"""Runs ffmpeg: progress as a percentage, a limit on the run time, and a clean stop on cancel or failure.
Copied from plugins/video/src/media/encode.py (itself from the convert plugin); messages say podcast and the
progress bar covers the last part of the run."""

import collections
import os
import queue
import subprocess
import threading
import time

from plugkit import ui
from plugkit.cancel import Cancelled, Failure

MIX_FROM = 90  # percent of the bar when the mix starts
BAR_EVERY = 0.5  # seconds between progress bars
STDERR_LINES = 20
TERMINATE_GRACE = 1.0  # seconds between terminate and kill


def last_line(text):
    """The last non-empty line, printable characters only, at most 300 of them."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return "".join(c for c in lines[-1] if c.isprintable())[:300] if lines else ""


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


def remove(path):
    try:
        os.unlink(path)
    except OSError:
        pass


def pump(stream, put):
    for line in stream:
        put(line)
    put(None)


def encode(argv, expected, dst, call, max_seconds):
    """Runs ffmpeg writing `dst`. Returns when it succeeds; a cancel raises Cancelled, a failure or the time limit
    raises Failure. In every other case than success `dst` is removed."""
    try:
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, errors="replace")
    except OSError as e:
        raise Failure(f"podcast: cannot run ffmpeg: {e.strerror or e}") from None
    call.track(proc)
    progress: queue.Queue = queue.Queue()
    errors: collections.deque = collections.deque(maxlen=STDERR_LINES)
    stdout, stderr = proc.stdout, proc.stderr
    assert stdout and stderr
    pumper = threading.Thread(target=pump, args=(stdout, progress.put), daemon=True)
    reader = threading.Thread(target=lambda: [errors.append(line) for line in stderr], daemon=True)
    pumper.start()
    reader.start()
    started = time.monotonic()
    last_bar = 0.0
    ok = False
    try:
        while True:
            if call.cancelled():
                raise Cancelled()
            if time.monotonic() - started > max_seconds:
                raise Failure(f"podcast: ffmpeg stopped after {max_seconds} seconds")
            try:
                line = progress.get(timeout=0.1)
            except queue.Empty:
                continue
            if line is None:
                break
            key, _, value = line.strip().partition("=")
            now = time.monotonic()
            if key == "out_time_us" and value.isdigit() and expected > 0 and now - last_bar >= BAR_EVERY:
                last_bar = now
                ui.bar(MIX_FROM + min(99 - MIX_FROM, int(int(value) / 1e6 * (99 - MIX_FROM) / expected)))  # the voices take the bar up to MIX_FROM
        try:
            code = proc.wait(max(0.1, max_seconds - (time.monotonic() - started)))
        except subprocess.TimeoutExpired:
            raise Failure(f"podcast: ffmpeg stopped after {max_seconds} seconds") from None
        if call.cancelled():
            raise Cancelled()
        if code != 0:
            pumper.join(1)  # the readers have the last lines once the pipes are closed
            reader.join(1)
            raise Failure(f"podcast: ffmpeg failed: {last_line(''.join(errors)) or f'exit code {code}'}")
        ok = True
    finally:
        if not ok:
            stop(proc)
            remove(dst)
