"""The DeepFilterNet server on the host: one POST per chunk of audio and the reading of its answer."""

import json
import time

from media import wav
from plugkit import net
from plugkit.cancel import Cancelled, Failure

TIMEOUT = 300  # seconds to wait for the answer to one chunk (about 1 s on a laptop)
CONNECT_TIMEOUT = 10  # seconds to connect (a cancel closes the connecting socket, so it never waits for this)
MAX_REPLY = 30_000_000  # bytes accepted in one answer: 61 s of stereo float32 is 23.5 MB
ERROR_CHARS = 300  # characters of the server's own error that are quoted
START_SERVER = "uv run --project plugins/denoise/server python plugins/denoise/server/src/serve.py"
RETRIES = 4  # more tries after a 503 (the server is busy with one request at a time)
BACKOFF = 0.5  # seconds, times the try number
URL_VAR = "DOCK_DENOISE_URL"


def pause(seconds, call):
    """Sleeps `seconds`, ending at once with Cancelled after a cancel."""
    end = time.monotonic() + seconds
    while (left := end - time.monotonic()) > 0:
        if call.cancelled():
            raise Cancelled()
        time.sleep(min(left, 0.1))


def denoise(base, samples, channels, call):
    """One POST /denoise of interleaved float samples; returns the denoised samples of the same length. Raises Failure with a
    message to show, Cancelled after a cancel."""
    where = net.shown(base)
    body = wav.pack(samples, channels)
    started = time.monotonic()
    for attempt in range(RETRIES + 1):
        status, data = net.request(base, "/denoise", body, call, service="denoise", var=URL_VAR,
                                   start=START_SERVER, read_timeout=TIMEOUT, max_reply=MAX_REPLY,
                                   connect_timeout=CONNECT_TIMEOUT, content_type="audio/wav")
        wait = BACKOFF * (attempt + 1)
        if status != 503 or attempt == RETRIES or time.monotonic() - started + wait > TIMEOUT:
            break
        pause(wait, call)  # the server is busy with another request: ask again shortly
    if status != 200:
        try:
            error = json.loads(data).get("error")
        except (ValueError, AttributeError):
            error = None
        detail = f": {str(error)[:ERROR_CHARS]}" if error else ""
        raise Failure(f"the denoise server at {where} answered HTTP {status}{detail}")
    out = wav.unpack(data, channels)
    if out is None or len(out) != len(samples):
        raise Failure(f"the denoise server at {where} sent a broken answer")
    return out
