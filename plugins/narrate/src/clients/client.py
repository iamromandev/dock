"""The narrate server client: one cancellable POST /speak per piece of text, with errors in words the user can act on.
The server's own error text is shown only for a refused request (HTTP 4xx), where it says which option was wrong;
for any other failure it is never shown, because it can quote the text being read."""

import base64
import binascii
import json

from files.wav import SAMPLE_RATE
from plugkit import net
from plugkit.cancel import Failure

URL_VAR = "DOCK_NARRATE_URL"
START_SERVER = "uv run --project plugins/narrate/server python plugins/narrate/server/src/serve.py"
TIMEOUT = 300  # seconds without data from the server (a cold server needs about 40)
CONNECT_TIMEOUT = 10  # seconds to connect (a cancel closes the connecting socket, so it never waits for this)
MAX_REPLY = 8_000_000  # bytes accepted in one answer
ERROR_CHARS = 300  # characters of a 4xx error that are quoted


def parse_reply(status, data, where):
    """Returns the PCM bytes of an answer or raises Failure with the message to show."""
    try:
        reply = json.loads(data)
        if not isinstance(reply, dict):
            raise TypeError("not an object")
    except (ValueError, TypeError):
        if status != 200:
            raise Failure(f"the narrate server at {where} answered HTTP {status}") from None
        raise Failure(f"the narrate server at {where} sent a broken answer") from None
    if 400 <= status < 500:
        error = reply.get("error")
        detail = f": {str(error)[:ERROR_CHARS]}" if error else ""
        raise Failure(f"the narrate server at {where} refused the request (HTTP {status}){detail}")
    if status != 200 or "error" in reply:
        raise Failure(f"the narrate server at {where} refused the request (HTTP {status})")
    if reply.get("sample_rate") != SAMPLE_RATE:
        raise Failure(f"the narrate server at {where} sent a sample rate other than {SAMPLE_RATE}")
    try:
        audio = base64.b64decode(reply["audio"], validate=True)
    except (KeyError, TypeError, ValueError, binascii.Error):
        raise Failure(f"the narrate server at {where} sent audio that is not valid base64") from None
    if len(audio) % 2 or not audio:
        raise Failure(f"the narrate server at {where} sent audio that is not 16-bit PCM")
    return audio


def speak(base, body, call):
    """One POST /speak; returns PCM bytes. Raises Failure with a message to show, Cancelled after a cancel."""
    status, data = net.request(base, "/speak", json.dumps(body).encode(), call, service="narrate", var=URL_VAR,
                               start=START_SERVER, read_timeout=TIMEOUT, max_reply=MAX_REPLY,
                               connect_timeout=CONNECT_TIMEOUT, content_type="application/json")
    return parse_reply(status, data, net.shown(base))
