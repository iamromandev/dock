"""The music server client: one cancellable streaming POST /generate, with errors in words the user can act on."""

import base64
import binascii
import http.client
import json
import urllib.parse

from plugkit.cancel import Cancelled, Failure, open_socket
from plugkit.net import shown

TIMEOUT = 600  # seconds without data from the server (a 30 s pass takes about 1.5 min)
CONNECT_TIMEOUT = 10
RATE = 32000
MAX_LINE = 64 * 1024 * 1024  # bytes in one answer line (90 s of PCM as base64 is about 7.7 MB)
URL_VAR = "DOCK_MUSIC_URL"


def valid_progress(step, steps):
    ints = all(isinstance(v, int) and not isinstance(v, bool) for v in (step, steps))
    return ints and steps > 0 and 0 <= step <= steps


def valid_seed(seed):
    return isinstance(seed, int) and not isinstance(seed, bool) and 0 <= seed < 2**32


def fetch(base, body, call, on_step, timeout=TIMEOUT):
    """Streams the answer: calls on_step(step, steps) per progress line and returns (pcm bytes, rate, seed). Raises
    Failure with a message to show, Cancelled after a cancel."""
    where = shown(base)
    parts = urllib.parse.urlsplit(base)
    conn = http.client.HTTPConnection(parts.hostname or "", parts.port)
    conn.auto_open = 0
    reaching = True
    try:
        conn.sock = open_socket(parts.hostname, parts.port or 80, call, CONNECT_TIMEOUT, timeout)
        reaching = False
        conn.request("POST", f"{parts.path.rstrip('/')}/generate", json.dumps(body).encode(),
                     {"Content-Type": "application/json"})
        resp = conn.getresponse()
        if resp.status != 200:
            raise Failure(f"the music server at {where} refused the request (HTTP {resp.status})")
        while raw := resp.readline(MAX_LINE + 1):
            if len(raw) > MAX_LINE:
                raise Failure("the music server sent an answer that is too large")
            if call.cancelled():
                raise Cancelled()
            if not raw.strip():
                continue
            line = json.loads(raw)
            if not isinstance(line, dict):
                raise Failure("the music server sent a bad answer line")
            if "error" in line:
                raise Failure("the music server reported an error")
            if "audio" in line:
                if not (isinstance(line.get("audio"), str) and isinstance(line.get("sample_rate"), int)
                        and isinstance(line.get("seed"), int)):
                    raise Failure("the music server sent a bad answer line")
                pcm = base64.b64decode(line["audio"], validate=True)
                if line["sample_rate"] != RATE or isinstance(line["sample_rate"], bool):
                    raise Failure("the music server sent audio at an unexpected sample rate")
                if len(pcm) % 2:
                    raise Failure("the music server sent audio with a broken length")
                if len(pcm) < RATE * 2:
                    raise Failure("the music server sent less than one second of audio")
                want = body["seconds"]
                if len(pcm) < want * RATE * 2:
                    raise Failure(f"the music server returned {len(pcm) / RATE / 2:.1f} s, not {want} s")
                if not valid_seed(line["seed"]):
                    raise ValueError("bad seed")
                return pcm, line["sample_rate"], line["seed"]
            if not valid_progress(line["step"], line["steps"]):
                raise Failure("the music server sent a bad progress line")
            on_step(line["step"], line["steps"])
    except (OSError, http.client.HTTPException) as e:
        if call.cancelled():
            raise Cancelled() from None
        if reaching:
            raise Failure(f"music server not reachable at {where}; start it with `dock music …` "
                          f"(or set {URL_VAR} if it runs elsewhere)") from None
        if isinstance(e, TimeoutError):
            raise Failure(f"timed out after {timeout:g} s waiting for the music server at {where}") from None
        raise Failure(f"the music server at {where} stopped answering") from None
    except (ValueError, KeyError, TypeError, AttributeError, binascii.Error) as e:
        if call.cancelled():
            raise Cancelled() from None
        if reaching:
            raise Failure(f"cannot reach the music server at {where}: {type(e).__name__}") from None
        raise Failure(f"the music server at {where} sent a broken answer: {type(e).__name__}") from None
    finally:
        conn.close()
    raise Failure("the music server ended the answer without audio")
