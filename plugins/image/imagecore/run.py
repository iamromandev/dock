"""The image command: checks the inputs, streams the image from the server and publishes the PNG file."""

import os

from dock_plugin import cancel, files, net, ui
from dock_plugin.cancel import Failure

from . import client
from .check import check

DEFAULT_URL = "http://host.docker.internal:7860"


def stream_image(base, body, call):
    """Runs in a thread: streams the answer with progress bars. Returns (png bytes, seed)."""
    def on_step(step, steps):
        if not call.cancelled():
            ui.bar(min(100, max(0, step / steps * 100)))

    return client.fetch(base, body, call, on_step, client.TIMEOUT)


def run(inputs, ctx):
    prompt = inputs.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip():
        raise Failure("image needs the input prompt", -32602)
    body, path = check(inputs, ctx.cwd)
    base = (os.environ.get("DOCK_IMAGE_URL") or DEFAULT_URL).rstrip("/")
    net.check_url(base, "DOCK_IMAGE_URL")
    ui.bar(None)
    with files.Outputs() as outputs:  # a failure or a cancel leaves no file of this run behind
        data, seed = cancel.run_worker(stream_image, (base, body, ctx.call), ctx.call, "image")
        outputs.publish([(path, data)], ctx.call)
    ui.bar(100, done=True)
    ui.say("info", f"seed {seed}")
    return {"files": [path]}
