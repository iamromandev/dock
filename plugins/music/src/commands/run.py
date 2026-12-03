"""The music command: checks the inputs, streams the audio from the server and publishes the WAV file."""

import io
import os
import wave

from clients import client
from plugkit import cancel, files, net, ui

from .check import check, free_path, stem_of

DEFAULT_URL = "http://host.docker.internal:7865"


def stream_audio(base, body, call):
    """Runs in a thread: streams the answer with progress bars. Returns (pcm bytes, rate, seed)."""
    def on_step(step, steps):
        if not call.cancelled():
            ui.bar(min(100, max(0, step / steps * 100)))

    return client.fetch(base, body, call, on_step, client.TIMEOUT)


def wav_bytes(pcm, rate):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()


def run(inputs, ctx):
    prompt, seconds, seed, name = check(inputs)
    if name is not None:
        path = os.path.join(ctx.cwd, name)
        files.Outputs.check([path])
    else:
        path = free_path(ctx.cwd, files.plain_name(stem_of(prompt), "output", 240))
    base = (os.environ.get("DOCK_MUSIC_URL") or DEFAULT_URL).rstrip("/")
    net.check_url(base, "DOCK_MUSIC_URL")
    ui.bar(None)
    with files.Outputs() as outputs:  # a failure or a cancel leaves no file of this run behind
        pcm, rate, seed = cancel.run_worker(
            stream_audio, (base, {"prompt": prompt, "seconds": seconds, "seed": seed}, ctx.call), ctx.call, "music")
        outputs.publish([(path, wav_bytes(pcm[:seconds * rate * 2], rate))], ctx.call)
    ui.bar(100, done=True)
    ui.say("info", f"seed {seed}")
    return {"file": path, "seconds": seconds, "seed": seed}
