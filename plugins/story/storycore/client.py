"""The Ollama client: one cancellable streaming POST /api/chat, with errors in words the user can act on."""

import http.client
import json
import os
import urllib.parse

from dock_plugin.cancel import Cancelled, Failure, open_socket
from dock_plugin.net import shown

DEFAULT_TIMEOUT = 300  # seconds without data from Ollama (DOCK_STORY_TIMEOUT shortens it, tests use that)
CONNECT_TIMEOUT = 10  # seconds to connect (a cancel closes the connecting socket, so it never waits for this)
ERROR_CHARS = 300


def read_timeout():
    """DOCK_STORY_TIMEOUT as a positive number of seconds, or the default when unset or empty."""
    raw = os.environ.get("DOCK_STORY_TIMEOUT")
    if not raw:
        return DEFAULT_TIMEOUT
    try:
        value = float(raw)
    except ValueError:
        value = 0.0
    if not 0 < value < 1e6:  # also rejects nan and inf
        raise Failure(f"DOCK_STORY_TIMEOUT must be a positive number of seconds, not {raw[:30]!r}")
    return value


def error_text(resp):
    try:
        return str(json.loads(resp.read(10_000))["error"])[:ERROR_CHARS]
    except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException):
        return f"HTTP {resp.status}"


def fetch(base, body, call, on_text, timeout):
    """Streams the answer: calls on_text(chunk) for each piece and returns (text, done_reason). Raises Failure with a
    message to show, Cancelled after a cancel. A stream that sends nothing for `timeout` seconds is a Failure."""
    where = shown(base)
    parts = urllib.parse.urlsplit(base)
    conn = http.client.HTTPConnection(parts.hostname or "", parts.port)
    conn.auto_open = 0
    reaching = True  # still making the connection
    text = ""
    try:
        conn.sock = open_socket(parts.hostname, parts.port or 80, call, CONNECT_TIMEOUT, timeout)
        reaching = False
        conn.request("POST", f"{parts.path.rstrip('/')}/api/chat", json.dumps(body).encode(),
                     {"Content-Type": "application/json"})
        resp = conn.getresponse()
        if resp.status != 200:
            hint = f' (run "ollama pull {body["model"]}")' if resp.status == 404 else ""
            raise Failure(f"the Ollama server at {where} refused the request: {error_text(resp)}{hint}")
        for raw in resp:
            if call.cancelled():
                raise Cancelled()
            if not raw.strip():
                continue
            line = json.loads(raw)
            if "error" in line:
                raise Failure(f"the Ollama server at {where} says: {str(line['error'])[:ERROR_CHARS]}")
            piece = line["message"]["content"]
            if not isinstance(piece, str):
                raise TypeError("content is not text")
            if piece:
                text += piece
                on_text(text)
            if line.get("done"):
                return text, line.get("done_reason")
    except (OSError, http.client.HTTPException) as e:
        if call.cancelled():
            raise Cancelled() from None
        if reaching:
            raise Failure(f"cannot reach the Ollama server at {where}: {getattr(e, 'reason', e) or type(e).__name__}") from None
        if isinstance(e, TimeoutError):
            raise Failure(f"timed out after {timeout:g} s waiting for the Ollama server at {where}") from None
        raise Failure(f"the Ollama server at {where} stopped answering") from None
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        if call.cancelled():
            raise Cancelled() from None
        if reaching:  # e.g. a bad host name or timeout, before any answer
            raise Failure(f"cannot reach the Ollama server at {where}: {type(e).__name__}") from None
        raise Failure(f"the Ollama server at {where} sent a broken answer: {type(e).__name__}") from None
    finally:
        conn.close()
    raise Failure(f"the Ollama server at {where} ended the answer before it was done")
