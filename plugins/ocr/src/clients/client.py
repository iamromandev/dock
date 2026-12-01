"""The ocr server client: one cancellable POST /ocr per page image, with errors in words the user can act on.
The returned Markdown is untrusted text: it is only written to a file, never executed or rendered."""

import base64
import json

from commands.check import MAX_IMAGE
from plugkit import net
from plugkit.cancel import Failure

URL_VAR = "DOCK_OCR_URL"
START_SERVER = "uv run --project plugins/ocr/server python plugins/ocr/server/src/serve.py"
TIMEOUT = 600  # seconds without data from the server (a cold load takes about 12, a page about 30)
CONNECT_TIMEOUT = 10  # seconds to connect (a cancel closes the connecting socket, so it never waits for this)
MAX_REPLY = 4_000_000  # bytes accepted in one answer


def parse_reply(status, data, where):
    """Returns the Markdown of an answer or raises Failure with the message to show."""
    if status == 503:
        raise Failure(f"the ocr server at {where} is busy with another request; try again in a moment")
    if status == 413:
        raise Failure(f"the ocr server at {where} refused the image as too large (HTTP 413); "
                      f"images must be at most {MAX_IMAGE // 1_000_000} MB")
    try:
        reply = json.loads(data)
        if not isinstance(reply, dict):
            raise TypeError("not an object")
    except (ValueError, TypeError):
        if status != 200:
            raise Failure(f"the ocr server at {where} answered HTTP {status}") from None
        raise Failure(f"the ocr server at {where} sent a broken answer") from None
    if status != 200:
        reason = reply.get("error")
        if status == 400 and isinstance(reason, str):  # it only describes the image, never its content
            raise Failure(f"the ocr server at {where} refused the image (HTTP 400): {reason[:200]}")
        raise Failure(f"the ocr server at {where} answered HTTP {status}")
    markdown = reply.get("markdown")
    if not isinstance(markdown, str):
        raise Failure(f"the ocr server at {where} sent a broken answer")
    return markdown


def read(base, image, call):
    """One POST /ocr; returns the Markdown. Raises Failure with a message to show, Cancelled after a cancel."""
    body = json.dumps({"image": base64.b64encode(image).decode()}).encode()
    status, data = net.request(base, "/ocr", body, call, service="ocr", var=URL_VAR, start=START_SERVER,
                               read_timeout=TIMEOUT, max_reply=MAX_REPLY, connect_timeout=CONNECT_TIMEOUT,
                               content_type="application/json")
    return parse_reply(status, data, net.shown(base))
