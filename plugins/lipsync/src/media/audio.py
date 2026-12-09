"""The audio as 16 kHz mono s16 samples for the model; the file given by the user is what the result carries."""

import subprocess
import time

from media.proc import PROTOCOLS, failed, spawn, stop
from plugkit.cancel import Cancelled, Failure

RATE = 16000
READ = 1 << 20


def pcm(path, call, max_seconds):
    """The first audio stream of `path` as s16le mono 16 kHz bytes, at most `max_seconds` of it. Whatever the file's own
    sample rate and channel count are, the model gets this; the output keeps the file's quality."""
    cmd = [
        "ffmpeg",
        "-nostdin",
        "-v",
        "error",
        *PROTOCOLS,
        "-i",
        path,
        "-vn",
        "-map",
        "0:a:0",
        "-ac",
        "1",
        "-ar",
        str(RATE),
        "-t",
        str(max_seconds),
        "-f",
        "s16le",
        "pipe:1",
    ]
    proc, tail = spawn(cmd, call, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE)
    assert proc.stdout
    chunks = []
    deadline = time.monotonic() + 600
    try:
        while data := proc.stdout.read1(READ):
            chunks.append(data)
            if call.cancelled():
                raise Cancelled()
            if time.monotonic() > deadline:
                raise Failure("lipsync: ffmpeg took too long to decode the audio")
        code = proc.wait()
    finally:
        stop(proc)
        proc.stdout.close()
    if call.cancelled():
        raise Cancelled()
    if code != 0:
        raise failed(tail, code)
    return b"".join(chunks)
