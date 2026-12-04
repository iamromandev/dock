"""The image server client: one cancellable streaming POST /generate, with errors in words the user can act on.
Copied from plugins/image/src/clients/client.py; differences: the whole stream is capped at 30 MB, and an error
line's message is shown (cut to one line)."""

import base64
import binascii
import http.client
import json
import urllib.parse

from plugkit.cancel import Cancelled, Failure, open_socket
from plugkit.net import shown

TIMEOUT = 300  # seconds without data from the server
CONNECT_TIMEOUT = 10  # seconds to connect (a cancel closes the connecting socket, so it never waits for this)
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
MAX_STREAM = 30 * 1024 * 1024  # bytes read from one answer, a PNG as base64 being the biggest part
MAX_ERROR = 200  # characters of a server error message shown


def valid_progress(step, steps):
    ints = all(isinstance(v, int) and not isinstance(v, bool) for v in (step, steps))
    return ints and steps > 0 and 0 <= step <= steps


def valid_seed(seed):
    return isinstance(seed, int) and not isinstance(seed, bool) and 0 <= seed < 2**32


def one_line(text):
    """`text` on one line of printable characters, cut to MAX_ERROR."""
    words = "".join(c if c.isprintable() else " " for c in str(text)).split()
    return " ".join(words)[:MAX_ERROR]


def fetch(base, body, call, on_step, timeout=TIMEOUT):
    """Streams the answer: calls on_step(step, steps) per progress line and returns (png bytes, seed). Raises Failure
    with a message to show, Cancelled after a cancel."""
    where = shown(base)
    parts = urllib.parse.urlsplit(base)
    conn = http.client.HTTPConnection(parts.hostname or "", parts.port)
    conn.auto_open = 0
    reaching = True  # still making the connection
    read = 0
    try:
        conn.sock = open_socket(parts.hostname, parts.port or 80, call, CONNECT_TIMEOUT, timeout)
        reaching = False
        conn.request("POST", f"{parts.path.rstrip('/')}/generate", json.dumps(body).encode(),
                     {"Content-Type": "application/json"})
        resp = conn.getresponse()
        if resp.status != 200:
            raise Failure(f"the image server at {where} refused the request (HTTP {resp.status})")
        while raw := resp.readline(MAX_STREAM - read + 1):
            read += len(raw)
            if read > MAX_STREAM:
                raise Failure("the image server sent an answer that is too large")
            if call.cancelled():
                raise Cancelled()
            if not raw.strip():
                continue
            line = json.loads(raw)
            if "error" in line:
                raise Failure(f"the image server reported an error: {one_line(line['error'])}")
            if "png" in line:
                data = base64.b64decode(line["png"], validate=True)
                if not data.startswith(PNG_MAGIC):
                    raise Failure("the image server sent data that is not a PNG")
                if not valid_seed(line["seed"]):
                    raise ValueError("bad seed")
                return data, line["seed"]
            if not valid_progress(line["step"], line["steps"]):
                raise Failure("the image server sent a bad progress line")
            on_step(line["step"], line["steps"])
    except (OSError, http.client.HTTPException) as e:
        if call.cancelled():
            raise Cancelled() from None
        if reaching:
            raise Failure(f"cannot reach the image server at {where}: {getattr(e, 'reason', e) or type(e).__name__}") from None
        if isinstance(e, TimeoutError):
            raise Failure(f"timed out after {timeout:g} s waiting for the image server at {where}") from None
        raise Failure(f"the image server at {where} stopped answering") from None
    except (ValueError, KeyError, TypeError, AttributeError, binascii.Error) as e:
        if call.cancelled():
            raise Cancelled() from None
        if reaching:  # e.g. a bad host name, before any answer
            raise Failure(f"cannot reach the image server at {where}: {type(e).__name__}") from None
        raise Failure(f"the image server at {where} sent a broken answer: {type(e).__name__}") from None
    finally:
        conn.close()
    raise Failure("the image server ended the answer without an image")
