"""The image server client: one cancellable streaming POST /generate per picture, with errors in words the user can
act on. Copied from the image plugin's client; the PNG is checked against the size that was asked for."""

import base64
import binascii
import http.client
import json
import struct
import urllib.parse
import zlib

from plugkit.cancel import Cancelled, Failure, open_socket
from plugkit.net import shown

MODEL = "z-image-turbo"
TIMEOUT = 300  # seconds without data from the server
CONNECT_TIMEOUT = 10  # seconds to connect (a cancel closes the connecting socket, so it never waits for this)
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
MAX_LINE = 64 * 1024 * 1024  # bytes in one answer line (a PNG as base64 is the biggest)


def valid_progress(step, steps):
    ints = all(isinstance(v, int) and not isinstance(v, bool) for v in (step, steps))
    return ints and steps > 0 and 0 <= step <= steps


def valid_seed(seed):
    return isinstance(seed, int) and not isinstance(seed, bool) and 0 <= seed < 2**32


def unreachable(where):
    return Failure(f"image server not reachable at {where}; start it with `dock image …` "
                   "(or set DOCK_IMAGE_URL if it runs elsewhere)")


def fetch(base, body, call, on_step, timeout=TIMEOUT):
    """Streams the answer: calls on_step(step, steps) per progress line and returns (png bytes, seed). Raises Failure
    with a message to show, Cancelled after a cancel."""
    where = shown(base)
    parts = urllib.parse.urlsplit(base)
    conn = http.client.HTTPConnection(parts.hostname or "", parts.port)
    conn.auto_open = 0
    reaching = True  # still making the connection
    try:
        conn.sock = open_socket(parts.hostname, parts.port or 80, call, CONNECT_TIMEOUT, timeout)
        reaching = False
        conn.request("POST", f"{parts.path.rstrip('/')}/generate", json.dumps(body).encode(),
                     {"Content-Type": "application/json"})
        resp = conn.getresponse()
        if resp.status != 200:
            raise Failure(f"the image server at {where} refused the request (HTTP {resp.status})")
        while raw := resp.readline(MAX_LINE + 1):
            if len(raw) > MAX_LINE:
                raise Failure("the image server sent an answer that is too large")
            if call.cancelled():
                raise Cancelled()
            if not raw.strip():
                continue
            line = json.loads(raw)
            if "error" in line:
                raise Failure("the image server reported an error")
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
            raise unreachable(where) from None
        if isinstance(e, TimeoutError):
            raise Failure(f"timed out after {timeout:g} s waiting for the image server at {where}") from None
        raise Failure(f"the image server at {where} stopped answering") from None
    except (ValueError, KeyError, TypeError, AttributeError, binascii.Error) as e:
        if call.cancelled():
            raise Cancelled() from None
        if reaching:  # e.g. a bad host name, before any answer
            raise unreachable(where) from None
        raise Failure(f"the image server at {where} sent a broken answer: {type(e).__name__}") from None
    finally:
        conn.close()
    raise Failure("the image server ended the answer without an image")


def png_size(data):
    """(width, height) from the PNG's IHDR chunk, or None when the data is too short or has no IHDR."""
    if len(data) < 24 or data[12:16] != b"IHDR":
        return None
    return struct.unpack(">II", data[16:24])


def png_intact(data):
    """True when the data is a PNG whose chunks all fit, have the right CRC and end with IEND at the very end."""
    pos, first, size = len(PNG_MAGIC), True, len(data)
    while pos + 12 <= size:
        length = struct.unpack(">I", data[pos:pos + 4])[0]
        end = pos + 12 + length
        if end > size:
            return False
        kind = data[pos + 4:pos + 8]
        if (kind == b"IHDR") != first or struct.unpack(">I", data[end - 4:end])[0] != zlib.crc32(data[pos + 4:end - 4]):
            return False
        if kind == b"IEND":
            return end == size
        pos, first = end, False
    return False


def generate(base, prompt, width, height, seed, call, model=MODEL):
    """One picture of `prompt` at width x height. `seed` is None for the first one (the server picks one).
    Returns (png bytes, seed). Raises Failure, Cancelled."""
    body = {"prompt": prompt, "width": width, "height": height, "steps": None, "seed": seed, "model": model}
    data, used = fetch(base, body, call, lambda step, steps: None)
    got = png_size(data)
    if got != (width, height):
        shape = f"{got[0]}x{got[1]}" if got else "unknown size"
        raise Failure(f"the image server sent a picture of {shape}, not {width}x{height}")
    if not png_intact(data):
        raise Failure("the image server sent a broken PNG")
    return data, used
