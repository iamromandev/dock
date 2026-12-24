"""Reads one PDF or Word file in a child process (work/extract.py) with a time and a memory limit. The file is not
trusted, and so neither is what the child says about it."""

import json
import os
import select
import signal
import stat
import subprocess
import sys
import time

from files.skip import Skip
from plugkit.cancel import Cancelled

EXTRACT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "extract.py")
TEXT_LIMIT = 20_000_000  # characters of text from one file
MAX_OUTPUT = 4 * TEXT_LIMIT  # bytes read from the child: that many characters of any script, as UTF-8

DAMAGED = "damaged"
MEMORY = "needs too much memory"
TOO_MUCH = "has too much text"
REASONS = {"password": "needs a password", "damaged": DAMAGED, "memory": MEMORY, "text": TOO_MUCH}


def _open(path, size):
    """A descriptor of the regular file at `path`, never of a link put there after the listing, and no larger than
    the `size` it was listed with (None: any)."""
    try:
        # O_NONBLOCK: opening a FIFO must not wait for a writer
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        raise Skip("cannot be read") from None
    status = os.fstat(fd)
    grown = size is not None and status.st_size > size
    if not stat.S_ISREG(status.st_mode) or grown:
        os.close(fd)
        raise Skip("changed while it was read" if grown else "cannot be read")
    return fd


def _output(proc, call, timeout):
    """Everything the child writes, then its exit. Raises Cancelled, or Skip past the time or size limit."""
    deadline = time.monotonic() + timeout
    out, pipe = bytearray(), proc.stdout.fileno()
    while True:
        if call.cancelled():
            raise Cancelled()
        left = deadline - time.monotonic()
        if left <= 0:
            raise Skip("takes too long to read")
        if not select.select([pipe], [], [], min(left, 0.1))[0]:
            continue
        block = os.read(pipe, 1 << 16)
        if not block:
            break
        out += block
        if len(out) > MAX_OUTPUT:
            raise Skip(TOO_MUCH)
    try:
        proc.wait(max(deadline - time.monotonic(), 0))
    except subprocess.TimeoutExpired:
        raise Skip("takes too long to read") from None
    return out


def _run(kind, fd, call, timeout):
    """The child's answer to the file open as `fd`, which it gets as its standard input."""
    argv = [sys.executable, "-I", EXTRACT, kind, str(TEXT_LIMIT)]
    with subprocess.Popen(argv, stdin=fd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env={}) as proc:
        try:
            call.track(proc)
            out = _output(proc, call, timeout)
        finally:
            proc.kill()  # nothing to do when it has ended
    if call.cancelled():  # a cancel kills the child: that is not the file's fault
        raise Cancelled()
    if proc.returncode == -signal.SIGKILL:  # not by us: the kernel, out of memory
        raise Skip(MEMORY)
    if proc.returncode != 0:
        raise Skip(DAMAGED)
    try:
        answer = json.loads(out)
    except MemoryError:
        raise Skip(MEMORY) from None
    except (ValueError, RecursionError):
        raise Skip(DAMAGED) from None
    if not isinstance(answer, dict):
        raise Skip(DAMAGED)
    if "error" in answer:
        raise Skip(REASONS.get(str(answer["error"]), DAMAGED))
    return answer


def _has_words(text):
    return any(c.isalnum() for c in text)


def _strings(items):
    return isinstance(items, list) and all(isinstance(item, str) for item in items)


def extract(kind, path, call, timeout=30, size=None):
    """The text of each page of the PDF at `path` (kind "pdf"), or the [heading, text] sections of the Word file
    (kind "docx"). Raises Skip(reason), or Cancelled."""
    if call.cancelled():
        raise Cancelled()
    fd = _open(path, size)
    try:
        answer = _run(kind, fd, call, timeout)
    finally:
        os.close(fd)
    if kind == "pdf":
        found = texts = answer.get("pages")
        well_formed, nothing = _strings(found), "no text, run ocr on it first"
    else:
        found, nothing = answer.get("sections"), "no text"
        well_formed = isinstance(found, list) and all(_strings(item) and len(item) == 2 for item in found)
        texts = [part for item in found for part in item] if well_formed else []
    if not well_formed:
        raise Skip(DAMAGED)
    if not any(map(_has_words, texts)):
        raise Skip(nothing)
    return found
