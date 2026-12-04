"""The narrate server client: one cancellable POST /speak per piece of text, with errors in words the user can act
on. Copied from plugins/video/src/clients/narrate.py, which was copied from the narrate plugin (its client, text chunks and WAV writer). The server's own error text is never
shown: it can quote the text being read."""

import base64
import binascii
import io
import json
import re
import wave

from plugkit import net
from plugkit.cancel import Failure

URL_VAR = "DOCK_NARRATE_URL"
START_SERVER = "dock narrate …"
MODEL = "kokoro"
SAMPLE_RATE = 24000
CHUNK = 400  # characters per request
TIMEOUT = 300  # seconds without data from the server (a cold server needs about 40)
CONNECT_TIMEOUT = 10  # seconds to connect (a cancel closes the connecting socket, so it never waits for this)
MAX_REPLY = 8_000_000  # bytes accepted in one answer
UNREACHABLE = "cannot reach the narrate server"  # how plugkit's net.request words a failed connection (pinned by a test)


class TooLong(Failure):
    """The narration of a scene is longer than the seconds left."""


def seconds(pcm):
    """The length of 16-bit mono PCM at the narrate rate."""
    return len(pcm) / 2 / SAMPLE_RATE


def write_wav(path, pcm):
    """Writes `pcm` (16-bit little-endian mono) as a WAV file at `path`."""
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(pcm)


def wav(pieces):
    """The bytes of a WAV file holding the PCM `pieces` (16-bit little-endian mono) one after another."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        for pcm in pieces:
            w.writeframes(pcm)
    return buf.getvalue()


def split_long(sentence, limit):
    """A sentence over the limit: pieces at spaces; a word over the limit is hard-split."""
    out: list[str] = []
    cur = ""
    for word in sentence.split():
        while len(word) > limit:
            if cur:
                out.append(cur)
                cur = ""
            out.append(word[:limit])
            word = word[limit:]
        if cur and len(cur) + 1 + len(word) > limit:
            out.append(cur)
            cur = word
        else:
            cur = f"{cur} {word}" if cur else word
    if cur:
        out.append(cur)
    return out


def chunks(text, limit=CHUNK):
    """Pieces of at most `limit` characters: sentences packed greedily, never across a paragraph."""
    out: list[str] = []
    for paragraph in re.split(r"\n\s*\n", text):
        cur = ""
        for sentence in re.split(r"(?<=[.!?…])\s+", " ".join(paragraph.split())):
            if not sentence:
                continue
            for piece in [sentence] if len(sentence) <= limit else split_long(sentence, limit):
                if cur and len(cur) + 1 + len(piece) > limit:
                    out.append(cur)
                    cur = piece
                else:
                    cur = f"{cur} {piece}" if cur else piece
        if cur:
            out.append(cur)
    return out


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


def piece(base, body, call):
    """One POST /speak; returns PCM bytes. Raises Failure with a message to show, Cancelled after a cancel."""
    try:
        status, data = net.request(base, "/speak", json.dumps(body).encode(), call, service="narrate", var=URL_VAR,
                                   start=START_SERVER, read_timeout=TIMEOUT, max_reply=MAX_REPLY,
                                   connect_timeout=CONNECT_TIMEOUT, content_type="application/json")
    except Failure as e:
        if str(e).startswith(UNREACHABLE):
            raise Failure(f"narrate server not reachable at {net.shown(base)}; start it with `dock narrate …` "
                          f"(or set {URL_VAR} if it runs elsewhere)") from None
        raise
    return parse_reply(status, data, net.shown(base))


def speak(base, text, voice, call, model=MODEL, remaining=None):
    """The PCM of `text` read in `voice`: one request per piece of at most CHUNK characters, joined. With
    `remaining` (seconds) it raises TooLong as soon as the pieces so far are longer than that."""
    out = bytearray()
    for part in chunks(text):
        out += piece(base, {"text": part, "voice": voice, "speed": 1.0, "model": model}, call)
        if remaining is not None and seconds(out) > remaining:
            raise TooLong(f"the narration is over {remaining:g} s")
    if not out:
        raise Failure("the narration has nothing to read aloud")
    return bytes(out)
