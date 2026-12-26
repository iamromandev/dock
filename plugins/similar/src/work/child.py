"""Has one image read by a child process (work/look.py) with a time and a memory limit. The image is not trusted, and
so neither is what the child writes: measures of exact types and lengths and a small JPEG, or a known error code, and
none of its text is shown. Carried over from the describe plugin's module of the same name: a fix in one has to be made
in the others."""

import json
import os
import re
import select
import signal
import stat
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime

from files.sources import MAX_BYTES, TOO_LARGE
from image.load import MAX_PIXELS
from image.measure import MAX_THUMBNAIL
from plugkit.cancel import Cancelled

LOOK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "look.py")
MAX_OUTPUT = 40_000  # bytes: the line of measures, under 2,000, and the thumbnail
JPEG = b"\xff\xd8\xff"
LENGTHS = {"bits": 64, "gray": 256, "tone": 48}  # bytes, written as hex
KEYS = {"width", "height", "taken", "flat", "sharp", *LENGTHS}
MAX_SHARP = 100  # the real ones stay under 40
DATE = re.compile(r"\d{4}:\d\d:\d\d \d\d:\d\d:\d\d", re.ASCII)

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


@dataclass(frozen=True)
class Look:
    width: int  # of the full picture, the right way up
    height: int
    taken: str | None  # "YYYY:MM:DD HH:MM:SS"
    bits: bytes
    gray: bytes
    tone: bytes
    flat: bool
    sharp: int
    thumbnail: bytes  # a JPEG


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


def _output(proc, call, timeout):
    """Everything the child writes, then its exit. Raises Cancelled, or NotDone past the time or size limit."""
    deadline = time.monotonic() + timeout
    out, pipe = bytearray(), proc.stdout.fileno()
    while True:
        if call.cancelled():
            raise Cancelled()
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
        if time.monotonic() > deadline:
            raise NotDone(TOO_LONG)
        try:
            proc.wait(0.1)
        except subprocess.TimeoutExpired:
            pass
    return bytes(out)


def _run(fd, call, timeout):
    """What the child writes when it ends well. It gets the image as its standard input."""
    with subprocess.Popen([sys.executable, "-I", LOOK], stdin=fd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          env={}) as proc:
        try:
            call.track(proc)
            out = _output(proc, call, timeout)
        finally:
            proc.kill()  # nothing to do when it has ended
    if call.cancelled():  # a cancel kills the child: that is not the image's fault
        raise Cancelled()
    if proc.returncode == -signal.SIGKILL:  # not by us: the kernel, out of memory
        raise NotDone(MEMORY)
    if proc.returncode != 0:
        raise NotDone(DAMAGED)
    return out


def _whole(value, low, high):
    return type(value) is int and low <= value <= high


def _date(text):
    """`text` if it is a date as EXIF writes it, else None."""
    if not isinstance(text, str) or not DATE.fullmatch(text):
        return None
    try:
        datetime.strptime(text, "%Y:%m:%d %H:%M:%S")
    except ValueError:
        return None
    return text


def _look(out):
    """The Look in what the child wrote. Raises NotDone."""
    line, _, thumbnail = out.partition(b"\n")
    try:
        head = json.loads(line)
    except (ValueError, RecursionError):
        raise NotDone(DAMAGED) from None
    if not isinstance(head, dict):
        raise NotDone(DAMAGED)
    if head.keys() == {"error"}:
        code = head["error"]
        raise NotDone(ERRORS.get(code, DAMAGED) if isinstance(code, str) else DAMAGED)
    if not (head.keys() == KEYS
            and _whole(head["width"], 1, MAX_PIXELS) and _whole(head["height"], 1, MAX_PIXELS)
            and head["width"] * head["height"] <= MAX_PIXELS
            and type(head["flat"]) is bool and _whole(head["sharp"], 0, MAX_SHARP)
            and all(isinstance(head[key], str) and len(head[key]) == 2 * length for key, length in LENGTHS.items())
            and thumbnail.startswith(JPEG) and len(thumbnail) <= MAX_THUMBNAIL):
        raise NotDone(DAMAGED)
    try:
        values = {key: bytes.fromhex(head[key]) for key in LENGTHS}
    except ValueError:
        raise NotDone(DAMAGED) from None
    if any(len(values[key]) != length for key, length in LENGTHS.items()):  # `fromhex` skips spaces
        raise NotDone(DAMAGED)
    return Look(head["width"], head["height"], _date(head["taken"]), flat=head["flat"], sharp=head["sharp"],
                thumbnail=thumbnail, **values)


def look(fd, size, call, timeout=60):
    """The Look of the image behind the descriptor `fd`, of `size` bytes. `fd` stays open and is read from its start.
    Raises NotDone or Cancelled."""
    if call.cancelled():
        raise Cancelled()
    if size > MAX_BYTES:
        raise NotDone(TOO_LARGE)
    os.lseek(fd, 0, os.SEEK_SET)  # the child shares the position, which is at the end after hashing the file
    return _look(_run(fd, call, timeout))
