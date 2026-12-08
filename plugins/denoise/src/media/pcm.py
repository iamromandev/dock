"""Runs ffmpeg to completion and returns its output. Adapted from plugins/clip (plugins cannot import each other)."""

import subprocess
import threading
import time
from array import array
from sys import byteorder

from media.probe import PROTOCOLS, last_line
from plugkit.cancel import Cancelled, Failure

POLL = 0.1
EXTRACT_TIMEOUT = 3600  # seconds, for up to two hours of audio
MEASURE_TIMEOUT = 1800
RATE = 48000


def drain(stream, buf, limit, over, proc):
    """Reads `stream` into the bytearray `buf`; past `limit` bytes it sets `over` and kills `proc` instead of reading on."""
    while chunk := stream.read(1 << 20):
        buf += chunk
        if limit is not None and len(buf) > limit:
            over.set()
            proc.kill()
            return


def capture(cmd, call, timeout, what, limit=None):
    """(stdout, stderr) of ffmpeg `cmd`; stdout is a bytearray. Raises Failure, Cancelled; a stuck ffmpeg is killed after
    `timeout` seconds, and one that writes more than `limit` bytes (if given) is killed and refused. `what` is the
    activity named in the messages."""
    try:
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except OSError as e:
        raise Failure(f"denoise: cannot run ffmpeg: {e.strerror or e}") from None
    call.track(proc)
    out, err, over = bytearray(), bytearray(), threading.Event()
    assert proc.stdout and proc.stderr
    readers = [threading.Thread(target=drain, args=(proc.stdout, out, limit, over, proc), daemon=True),
               threading.Thread(target=drain, args=(proc.stderr, err, 1 << 20, threading.Event(), proc), daemon=True)]
    for r in readers:
        r.start()
    deadline = time.monotonic() + timeout
    while True:
        try:
            proc.wait(timeout=POLL)
            break
        except subprocess.TimeoutExpired:
            if call.cancelled() or time.monotonic() > deadline:
                proc.kill()
                proc.wait()
                if call.cancelled():
                    raise Cancelled() from None
                raise Failure(f"denoise: {what} took too long") from None
    for r in readers:
        r.join()
    if call.cancelled():
        raise Cancelled()
    if over.is_set():
        raise Failure("denoise: the audio is longer than denoise handles")
    if proc.returncode != 0:
        raise Failure(f"denoise: cannot {what}: {last_line(err.decode(errors='replace')) or 'ffmpeg failed'}")
    return out, err.decode(errors="replace")


def extract(path, channels, call, max_bytes):
    """The first audio stream as interleaved float samples at 48 kHz with `channels` (1 or 2) channels. More than
    `max_bytes` of samples (a header can understate the duration) is refused, not read."""
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-protocol_whitelist", PROTOCOLS, "-i", path,
           "-map", "0:a:0", "-vn", "-ac", str(channels), "-ar", str(RATE), "-f", "f32le", "pipe:1"]
    out, _ = capture(cmd, call, EXTRACT_TIMEOUT, "read the audio", max_bytes)
    samples = array("f")
    samples.frombytes(memoryview(out)[: len(out) // (4 * channels) * 4 * channels])  # a view: no slice copy
    del out
    if byteorder == "big":
        samples.byteswap()
    return samples


def measure(wav, filter_, call):
    """ffmpeg's report of running `filter_` over the file `wav` (stderr text)."""
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "info", "-i", wav, "-af", filter_, "-f", "null", "-"]
    return capture(cmd, call, MEASURE_TIMEOUT, "measure the loudness")[1]
