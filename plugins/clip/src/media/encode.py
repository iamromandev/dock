"""Copied from plugins/subtitle (plugins cannot import each other); `span` is added.

Runs ffmpeg: progress as a percentage, a limit on the run time, and a clean stop on cancel or failure."""

import collections
import os
import queue
import subprocess
import threading
import time

from media.probe import last_line
from plugkit import ui
from plugkit.cancel import Cancelled, Failure

BAR_EVERY = 0.5  # seconds between progress bars
STDERR_LINES = 20
TERMINATE_GRACE = 1.0  # seconds between terminate and kill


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


def encode(argv, expected, dst, call, max_seconds, cwd=None, span=(0, 100)):
    """Runs ffmpeg writing `dst`. Returns when it succeeds; a cancel raises Cancelled, a failure or the time limit raises
    Failure. In every other case than success `dst` is removed. The progress bar goes over `span`=(from, to) percent;
    only a span that ends at 100 finishes the bar."""
    low, high = span
    try:
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, errors="replace", cwd=cwd)
    except OSError as e:
        raise Failure(f"clip: cannot run ffmpeg: {e.strerror or e}") from None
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
    shown = 0  # the bar never goes back: out_time_us can step back a little with reordered frames
    ok = False
    try:
        ui.bar(low)
        while True:
            if call.cancelled():
                raise Cancelled()
            if time.monotonic() - started > max_seconds:
                raise Failure(f"clip: stopped after {max_seconds} seconds")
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
                shown = max(shown, min(99, int(int(value) / 1e6 * 100 / expected)))
                ui.bar(low + shown * (high - low) // 100)
        code = proc.wait()
        if call.cancelled():
            raise Cancelled()
        if code != 0:
            pumper.join(1)  # the readers have the last lines once the pipes are closed
            reader.join(1)
            raise Failure(f"clip: ffmpeg failed: {last_line(''.join(errors)) or f'exit code {code}'}")
        ok = True
    finally:
        if not ok:
            stop(proc)
            remove(dst)
    if high == 100:
        ui.bar(100, done=True)
    else:
        ui.bar(high)
