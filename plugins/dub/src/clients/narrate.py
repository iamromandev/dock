"""The narrate server on the host: one POST /speak per line, as a WAV. Adapted from plugins/podcast/src/audio/narrate.py
(plugins cannot import each other). The server's own error is shown only for a refused request (HTTP 4xx), where it
says which option was wrong."""

import base64
import binascii
import io
import json
import time
import wave

from plugkit import net
from plugkit.cancel import Cancelled, Failure

URL_VAR = "DOCK_NARRATE_URL"
START_SERVER = "dock narrate …"
SAMPLE_RATE = 24000
TIMEOUT = 60  # seconds without data from the server for one line
CONNECT_TIMEOUT = 10
MAX_REPLY = 8_000_000  # bytes accepted in one answer
ERROR_CHARS = 300  # characters of a 4xx error that are quoted
RETRY_WAIT = 2.0  # seconds before the one retry
HEALTH_TIMEOUT = 10  # seconds for GET /health
RETRY_ON = ("timed out", "cannot reach", "stopped answering")  # how plugkit's net.request words a timeout or a lost connection


def wav(pcm):
    """The bytes of a WAV file holding 16-bit little-endian mono PCM at the narrate rate."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(pcm)
    return buf.getvalue()


def pause(call, seconds):
    """Waits `seconds`, ending at once on a cancel (then Cancelled is raised)."""
    end = time.monotonic() + seconds
    while not call.cancelled() and (left := end - time.monotonic()) > 0:
        time.sleep(min(left, 0.05))
    if call.cancelled():
        raise Cancelled()


def languages(base, call):
    """The language codes the narrate server offers (GET /health), or None when it does not say. Raises Failure
    (naming the server and how to start it when it cannot be reached), Cancelled."""
    status, data = net.request(base, "/health", None, call, service="narrate", var=URL_VAR, start=START_SERVER,
                               read_timeout=HEALTH_TIMEOUT, max_reply=MAX_REPLY, connect_timeout=CONNECT_TIMEOUT,
                               method="GET")
    try:
        reply = json.loads(data)
    except ValueError:
        reply = None
    if status != 200 or not isinstance(reply, dict):
        raise Failure(f"the narrate server at {net.shown(base)} did not answer /health properly (HTTP {status})")
    offered = reply.get("languages")
    return [str(code) for code in offered] if isinstance(offered, dict) else None


def parse_reply(status, data, where, label):
    """The WAV of an answer, or Failure with the message to show."""
    try:
        reply = json.loads(data)
        if not isinstance(reply, dict):
            raise TypeError("not an object")
    except (ValueError, TypeError):
        reply = None
    if 400 <= status < 500:
        error = reply.get("error") if reply else None
        detail = f": {str(error)[:ERROR_CHARS]}" if error else ""
        raise Failure(f"the narrate server at {where} refused {label} (HTTP {status}){detail}")
    if reply is None or status != 200 or "error" in reply:
        raise Failure(f"the narrate server at {where} failed on {label} (HTTP {status})")
    if reply.get("sample_rate") != SAMPLE_RATE:
        raise Failure(f"the narrate server at {where} sent a sample rate other than {SAMPLE_RATE}")
    try:
        audio = base64.b64decode(reply["audio"], validate=True)
    except (KeyError, TypeError, ValueError, binascii.Error):
        raise Failure(f"the narrate server at {where} sent audio that is not valid base64") from None
    if len(audio) % 2 or not audio:
        raise Failure(f"the narrate server at {where} sent audio that is not 16-bit PCM")
    return wav(audio)


def speak(base, text, voice, lang, call, label, speed=1.0):
    """The WAV of `text` read in `voice` (a voice of language `lang`) at `speed`. A timeout or a lost connection is
    tried once more; after that the Failure names `label` (such as "segment 7"). A refused request (HTTP 4xx) is
    not retried. Raises Failure, Cancelled after a cancel."""
    body = json.dumps({"text": text, "voice": voice, "speed": speed, "lang": lang}).encode()
    for attempt in (1, 2):
        try:
            status, data = net.request(base, "/speak", body, call, service="narrate", var=URL_VAR, start=START_SERVER,
                                       read_timeout=TIMEOUT, max_reply=MAX_REPLY, connect_timeout=CONNECT_TIMEOUT,
                                       content_type="application/json")
        except Failure as e:
            if attempt == 1 and str(e).startswith(RETRY_ON):
                pause(call, RETRY_WAIT)
                continue
            raise Failure(f"{label}: {e}") from None
        return parse_reply(status, data, net.shown(base), label)
    raise AssertionError("unreachable")
