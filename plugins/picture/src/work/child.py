"""Does one image in a child process (work/picture.py) with a time and a memory limit. The image is not trusted, and
so neither is what the child says about it: every field is checked, and none of its text is shown."""

import json
import os
import select
import signal
import stat
import subprocess
import sys
import time
from dataclasses import dataclass

from files.sources import MAX_BYTES, TOO_LARGE
from plugkit.cancel import Cancelled, Failure

PICTURE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "picture.py")
MAX_OUTPUT = 4_000  # bytes of the child's answer, which is one short line
MAX_PIXELS = 100_000_000
MAX_RESULT = 1_000_000_000  # bytes, MOST_OUTPUT of the child
WRITTEN = ("JPEG", "PNG", "WEBP", "AVIF")
FORMATS = (*WRITTEN, "HEIC", "TIFF")
ASKED = ("action", "to", "quality", "quality_given", "under", "size", "enlarge", "shape", "box", "turn", "keep")

UNREADABLE = "cannot be read"
DAMAGED = "damaged"
MEMORY = "needs too much memory: try resize, or --to webp"
TOO_LONG = "takes too long"
UNDER = "cannot get under the limit, only down to {}: try resize, or --to webp"
ERRORS = {
    "damaged": DAMAGED,
    "format": "not a supported image",
    "frames": "animated or multi-page, which is not supported",
    "pixels": "too large: the picture or the result has over 100 megapixels, or a side longer than the format takes",
    "memory": MEMORY,
    "big": "the result would be over 1 GB",
    "small": "too small for this size: add --enlarge",
    "box": "the box reaches outside the picture",
    "already": "already small: the result would not be smaller",
    "strip": "strip works on JPEG, PNG and WEBP files only: use convert",
    "name": "strip keeps the format, and the extension of -o is another one",
}
NOTES = {
    "white": "transparent parts became white",
    "cmyk": "CMYK colours became RGB",
    "bits": "more than 8 bits per channel became 8",
    "quality": "--quality has no effect on PNG",
    "xmp": "some of the metadata could not be kept",
    "colour": "its colours may look different: the file describes them in a way that new files don't",
}


class NotDone(Exception):
    """This image is not done. The message is a fixed reason, never text from the file or the child."""


@dataclass(frozen=True)
class Answer:
    format: str  # of the result; for `info` of the image, as the next three are
    width: int
    height: int
    size: int  # bytes
    notes: tuple[str, ...]  # keys of NOTES
    location: bool  # these two are only told for `info`
    hidden: bool


def amount(size):
    """A number of bytes as people read it, never rounded down (1 KB = 1000 bytes)."""
    for unit, name in ((1_000_000, "MB"), (1000, "KB")):
        if size >= unit:
            tenths = -(-size * 10 // unit)
            return f"{tenths // 10}.{tenths % 10} {name}"
    return f"{size} B"


def _open(path):
    """(descriptor, size) of the regular file at `path`, never of a link put there after the listing."""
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
    return out


def _is_whole(value, least=0):
    return type(value) is int and value >= least


def _refuse(answer):
    """Raises what the error code of the child stands for."""
    code, reached = answer["error"], answer.get("reached")
    if code == "full":
        raise Failure("picture: the disk is full")
    if code == "under" and _is_whole(reached) and reached <= MAX_RESULT:
        raise NotDone(UNDER.format(amount(reached)))
    raise NotDone(ERRORS.get(code, DAMAGED) if isinstance(code, str) else DAMAGED)


def _checked(answer, formats, size):
    """The child's answer as an Answer, if each field is what it can be. `size` is what the file really has."""
    notes = answer.get("notes")
    width, height = answer.get("width"), answer.get("height")
    fine = (
        answer.get("format") in formats
        and _is_whole(width, 1) and _is_whole(height, 1) and width * height <= MAX_PIXELS
        and _is_whole(answer.get("size"), 1) and answer["size"] == size
        and isinstance(notes, list) and all(isinstance(note, str) and note in NOTES for note in notes)
        and type(answer.get("location")) is bool and type(answer.get("hidden")) is bool
    )
    if not fine:
        raise NotDone(DAMAGED)
    return Answer(answer["format"], width, height, size, tuple(notes), answer["location"], answer["hidden"])


def _run(argv, fd, out_fd, call, timeout, tick):
    """The JSON object the child answers with. It gets the image as its standard input."""
    with subprocess.Popen(argv, stdin=fd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env={},
                          pass_fds=() if out_fd is None else (out_fd,)) as proc:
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
    try:
        answer = json.loads(out)
    except (ValueError, RecursionError):
        raise NotDone(DAMAGED) from None
    if not isinstance(answer, dict):
        raise NotDone(DAMAGED)
    return answer


def run(source, out_fd, request, call, timeout=120, tick=lambda: None):
    """Does what `request` asks to the image `source` and writes the result to `out_fd`, an empty file (None for
    `info`, which has no result). `tick` is called about every 0.1 s meanwhile. Raises NotDone, Cancelled, or Failure when the disk is full."""
    if call.cancelled():
        raise Cancelled()
    asked = json.dumps({name: getattr(request, name) for name in ASKED})  # without the file names
    fd, size = _open(source.path)
    try:
        argv = [sys.executable, "-I", PICTURE, asked, str(-1 if out_fd is None else out_fd)]
        answer = _run(argv, fd, out_fd, call, timeout, tick)
    finally:
        os.close(fd)
    if "error" in answer:
        _refuse(answer)
    if out_fd is None:
        return _checked(answer, FORMATS, size)
    return _checked(answer, (request.to,) if request.to else WRITTEN, os.fstat(out_fd).st_size)
