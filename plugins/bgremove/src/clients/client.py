"""The bgremove server on the host: one POST of a PNG and the reading of the mask it answers."""

import io
import json
import time

from PIL import Image

from plugkit import net
from plugkit.cancel import Cancelled, Failure

TIMEOUT = 120  # seconds to wait for the mask of one image (about 8 s on a laptop)
CONNECT_TIMEOUT = 10  # seconds to connect (a cancel closes the connecting socket, so it never waits for this)
MAX_REPLY = 20_000_000  # bytes accepted in one answer: a 2048 px L mask is at most 4.3 MB
ERROR_CHARS = 300  # characters of the server's own error that are quoted
START_SERVER = "uv run --project plugins/bgremove/server python plugins/bgremove/server/src/serve.py"
BACKOFF = 0.5  # seconds, times the try number, after a 503 (the server does one request at a time)
MAX_STEP = 2.0  # the longest wait between two tries; one inference takes 10 s or more, so tries go on until TIMEOUT
URL_VAR = "DOCK_BGREMOVE_URL"


def pause(seconds, call):
    """Sleeps `seconds`, ending at once with Cancelled after a cancel."""
    end = time.monotonic() + seconds
    while (left := end - time.monotonic()) > 0:
        if call.cancelled():
            raise Cancelled()
        time.sleep(min(left, 0.1))


def mask(base, png, size, call):
    """One POST /mask of PNG bytes; returns the L mask, which must be `size`. Raises Failure with a message to show,
    Cancelled after a cancel."""
    where = net.shown(base)
    started = time.monotonic()
    attempt = 0
    while True:
        status, data = net.request(base, "/mask", png, call, service="bgremove", var=URL_VAR, start=START_SERVER,
                                   read_timeout=TIMEOUT, max_reply=MAX_REPLY, connect_timeout=CONNECT_TIMEOUT,
                                   content_type="image/png")
        attempt += 1
        wait = min(BACKOFF * attempt, MAX_STEP)
        if status != 503 or time.monotonic() - started + wait > TIMEOUT:
            break
        pause(wait, call)  # the server is busy with another request: ask again shortly
    if status != 200:
        try:
            error = json.loads(data).get("error")
        except (ValueError, AttributeError):
            error = None
        detail = f": {str(error)[:ERROR_CHARS]}" if error else ""
        raise Failure(f"the bgremove server at {where} answered HTTP {status}{detail}")
    try:
        with Image.open(io.BytesIO(data), formats=["PNG"]) as img:
            img.load()
            out = img.copy()
    except (OSError, ValueError, SyntaxError):
        out = None
    if out is None or out.mode != "L" or out.size != size:
        raise Failure(f"the bgremove server at {where} sent a broken answer")
    return out
