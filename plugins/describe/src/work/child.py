"""Has one image read by a child process (work/shrink.py) with a time and a memory limit. The image is not trusted, and
so neither is what the child writes: it is a small JPEG or a known error code, and none of its text is shown."""

import json
import os
import select
import signal
import stat
import subprocess
import sys
import time

from files.sources import MAX_BYTES, TOO_LARGE
from plugkit.cancel import Cancelled

SHRINK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "shrink.py")
MAX_OUTPUT = 2_000_000  # bytes, what `llm.chat` takes as an image
JPEG = b"\xff\xd8\xff"

UNREADABLE = "cannot be read"
DAMAGED = "damaged"
MEMORY = "needs too much memory"
TOO_LONG = "takes too long"
ERRORS = {
    "damaged": DAMAGED,
    "format": "not a supported image",
    "frames": "animated or multi-page, which is not supported",
    "pixels": "too large: over 100 megapixels",
    "memory": MEMORY,
}


class NotDone(Exception):
    """This image is not done. The message is a fixed reason, never text from the file or the child."""


def open_image(path):
    """(descriptor, size) of the regular file at `path`, never of a link put there after the listing. The caller closes it."""
    try:
        # O_NONBLOCK: opening a FIFO must not wait for a writer
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        raise NotDone(UNREADABLE) from None
    status = os.fstat(fd)
    regular = stat.S_ISREG(status.st_mode)
    if not regular or status.st_size > MAX_BYTES:
        os.close(fd)
        raise NotDone(TOO_LARGE if regular else UNREADABLE)
    return fd, status.st_size


def _output(proc, call, timeout, tick):
    """Everything the child writes, then its exit; calls `tick` while it waits. Raises Cancelled, or NotDone past the time or size limit."""
    deadline = time.monotonic() + timeout
    out, pipe = bytearray(), proc.stdout.fileno()
    while True:
        if call.cancelled():
            raise Cancelled()
        tick()
        left = deadline - time.monotonic()
        if left <= 0:
            raise NotDone(TOO_LONG)
        if not select.select([pipe], [], [], min(left, 0.1))[0]:
            continue
        block = os.read(pipe, 1 << 16)
        if not block:
            break
        out += block
        if len(out) > MAX_OUTPUT:
            raise NotDone(DAMAGED)
    # The pipe can close before the process ends, so a cancel is looked for here too.
    while proc.poll() is None:
        if call.cancelled():
            raise Cancelled()
        tick()
        if time.monotonic() > deadline:
            raise NotDone(TOO_LONG)
        try:
            proc.wait(0.1)
        except subprocess.TimeoutExpired:
            pass
    return bytes(out)


def _run(fd, call, timeout, tick):
    """What the child writes when it ends well. It gets the image as its standard input."""
    with subprocess.Popen([sys.executable, "-I", SHRINK], stdin=fd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          env={}) as proc:
        try:
            call.track(proc)
            out = _output(proc, call, timeout, tick)
        finally:
            proc.kill()  # nothing to do when it has ended
    if call.cancelled():  # a cancel kills the child: that is not the image's fault
        raise Cancelled()
    if proc.returncode == -signal.SIGKILL:  # not by us: the kernel, out of memory
        raise NotDone(MEMORY)
    if proc.returncode != 0:
        raise NotDone(DAMAGED)
    return out


def _reason(out):
    """What the error code in the child's answer stands for."""
    try:
        code = json.loads(out)["error"]
    except (ValueError, RecursionError, TypeError, KeyError):
        return DAMAGED
    return ERRORS.get(code, DAMAGED) if isinstance(code, str) else DAMAGED


def shrink(fd, size, call, timeout=120, tick=lambda: None):
    """The image behind the descriptor `fd`, of `size` bytes, as a small clean JPEG. `fd` stays open and is read from its
    start. `tick` is called about every 0.1 s meanwhile. Raises NotDone or Cancelled."""
    if call.cancelled():
        raise Cancelled()
    if size > MAX_BYTES:
        raise NotDone(TOO_LARGE)
    os.lseek(fd, 0, os.SEEK_SET)  # the child shares the position, which is at the end after hashing the file
    out = _run(fd, call, timeout, tick)
    if not out.startswith(JPEG):
        raise NotDone(_reason(out))
    return out
