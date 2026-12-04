"""The narrate command: checks the inputs, fetches the speech piece by piece and publishes the WAV file."""

import os

from clients import client
from files import wav
from files.source import read_source
from plugkit import cancel, net, ui
from plugkit import files as kitfiles
from plugkit.cancel import Failure
from text import text

from .check import MODEL, check

DEFAULT_URL = "http://host.docker.internal:7861"
MAX_TEXT = 20_000  # characters of speech text
MAX_PCM = 100_000_000  # bytes of PCM in one file (about 35 minutes)


def speak_all(base, pieces, voice, speed, call, lang=None):
    """Runs in a thread: one request per piece, with progress bars. Returns the PCM of each piece."""
    out = []
    total = 0
    for piece in pieces:
        body = {"text": piece, "voice": voice, "speed": speed, "model": MODEL}
        if lang:
            body["lang"] = lang
        out.append(client.speak(base, body, call))
        total += len(out[-1])
        if total > MAX_PCM:
            raise Failure("the narrate server sent more audio than the limit")
        if len(out) < len(pieces) and not call.cancelled():
            ui.bar(min(99, int(len(out) / len(pieces) * 100)))
    return out


def run(inputs, ctx):
    name = inputs.get("file")
    if not isinstance(name, str) or not name:
        raise Failure("narrate needs the input file", -32602)
    if any(not isinstance(inputs.get(k), str | None) for k in ("voice", "speed", "output", "lang")):
        raise Failure("voice, speed, output and lang must be strings", -32602)
    base = (os.environ.get("DOCK_NARRATE_URL") or DEFAULT_URL).rstrip("/")
    net.check_url(base, client.URL_VAR)
    model = os.environ.get("DOCK_NARRATE_MODEL") or MODEL
    if model != MODEL:
        raise Failure(f"DOCK_NARRATE_MODEL must be {MODEL}, not {model[:30]}")
    voice, speed, path, lang = check(inputs, ctx.cwd)
    source, raw = read_source(name, ctx.in_dir, ctx.work)
    speech = text.speech_text(raw, source)
    if not any(c.isalnum() for c in speech):
        raise Failure(f"{source} has nothing to read aloud")
    if len(speech) > MAX_TEXT:
        raise Failure(f"{source} has {len(speech)} characters to read; the limit is {MAX_TEXT}")
    pieces = text.chunks(speech)
    ui.bar(None)
    with kitfiles.Outputs() as outputs:  # a failure or a cancel leaves no file of this run behind
        pcm = cancel.run_worker(speak_all, (base, pieces, voice, speed, ctx.call, lang), ctx.call, "narrate")
        outputs.publish([(path, wav.encode(pcm))], ctx.call)
    seconds = sum(len(p) for p in pcm) / 2 / wav.SAMPLE_RATE
    ui.bar(100, done=True)
    ui.say("info", f"saved {os.path.basename(path)} ({int(seconds) // 60}:{int(seconds) % 60:02d})")
    return {"files": [path], "seconds": round(seconds, 1)}
