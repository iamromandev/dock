"""The lipsync server on the host: one POST of a chunk of frames and the reading of the frames it answers."""

import json
import time

from clients import wire
from plugkit import net
from plugkit.cancel import Cancelled, Failure

TIMEOUT = 600  # seconds to wait for one chunk (10 s of 720p takes minutes on a laptop)
CONNECT_TIMEOUT = 10  # seconds to connect (a cancel closes the connecting socket, so it never waits for this)
HEALTH_TIMEOUT = 10  # seconds for the cheap busy check
MAX_REPLY = wire.MAX_REPLY  # bytes accepted in one answer: the most the server will send
ERROR_CHARS = 300  # characters of the server's own error that are quoted
START_SERVER = "uv run --project plugins/lipsync/server python plugins/lipsync/server/src/serve.py"
BACKOFF = 0.5  # seconds, times the try number, while the server is busy (it does one chunk at a time)
MAX_STEP = 2.0  # the longest wait between two tries; a chunk takes minutes, so tries go on until TIMEOUT
URL_VAR = "DOCK_LIPSYNC_URL"
STOPPED = "stopped answering"  # plugkit's text for a connection that broke after it was made


def pause(seconds, call):
    """Sleeps `seconds`, ending at once with Cancelled after a cancel."""
    end = time.monotonic() + seconds
    while (left := end - time.monotonic()) > 0:
        if call.cancelled():
            raise Cancelled()
        time.sleep(min(left, 0.1))


def is_busy(base, call):
    """Whether the server says it is working on another chunk: a cheap GET before the body is sent, since a busy
    server cannot answer a 503 while a client is still uploading megabytes. A server without /health is not busy."""
    status, data = net.request(
        base,
        "/health",
        None,
        call,
        service="lipsync",
        var=URL_VAR,
        start=START_SERVER,
        read_timeout=HEALTH_TIMEOUT,
        max_reply=10_000,
        connect_timeout=CONNECT_TIMEOUT,
        method="GET",
    )
    if status != 200:
        return False
    try:
        return json.loads(data).get("busy") is True
    except ValueError, AttributeError:
        return False


def sync(base, fps, wav_bytes, frames, call, pad=(0, 0)):
    """One POST /sync of JPEG `frames` and the 16 kHz mono WAV of the same span (`pad` samples of neighbouring audio
    at its start and end); returns (found flags, JPEG frames), as many of each as were sent. Raises Failure with a
    message to show, Cancelled after a cancel. A busy server (by /health, a 503, or a connection that broke while the
    body was going out) is asked again with a growing wait until TIMEOUT."""
    where = net.shown(base)
    body = wire.pack_request(fps, wav_bytes, frames, pad)
    started = time.monotonic()
    attempt = 0
    while True:
        attempt += 1
        wait = min(BACKOFF * attempt, MAX_STEP)
        out_of_time = time.monotonic() - started + wait > TIMEOUT
        if is_busy(base, call):
            if out_of_time:
                raise Failure(
                    f"the lipsync server at {where} is busy (HTTP 503): another chunk is being synced"
                )
            pause(wait, call)
            continue
        try:
            status, data = net.request(
                base,
                "/sync",
                body,
                call,
                service="lipsync",
                var=URL_VAR,
                start=START_SERVER,
                read_timeout=TIMEOUT,
                max_reply=MAX_REPLY,
                connect_timeout=CONNECT_TIMEOUT,
                content_type="application/x-tar",
            )
        except Failure as e:
            if STOPPED not in str(e) or out_of_time:
                raise
            pause(wait, call)  # a server that turned busy after the check hangs up on the upload: ask again
            continue
        if status != 503 or out_of_time:
            break
        pause(wait, call)  # the server is busy with another chunk: ask again shortly
    if status != 200:
        try:
            error = json.loads(data).get("error")
        except ValueError, AttributeError:
            error = None
        detail = f": {str(error)[:ERROR_CHARS]}" if error else ""
        raise Failure(f"the lipsync server at {where} answered HTTP {status}{detail}")
    try:
        found, out = wire.unpack_response(data)
    except wire.WireError:
        found = out = None
    if found is None or out is None or len(out) != len(frames):
        raise Failure(f"the lipsync server at {where} sent a broken answer")
    return found, out
