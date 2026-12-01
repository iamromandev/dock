"""The ocr command: checks the inputs, reads each page through the server and publishes the Markdown file."""

import os

from clients import client
from files.source import read_source
from plugkit import cancel, net, ui
from plugkit import files as kitfiles
from plugkit.cancel import Failure

from .check import check

DEFAULT_URL = "http://host.docker.internal:7863"


def read_all(base, pages, call):
    """Runs in a thread: one request per page, with progress bars. Returns the Markdown of each page."""
    out = []
    for page in pages:
        out.append(client.read(base, page, call))
        if len(out) < len(pages) and not call.cancelled():
            ui.bar(min(99, int(len(out) / len(pages) * 100)))
    return out


def run(inputs, ctx):
    name = inputs.get("file")
    if not isinstance(name, str) or not name:
        raise Failure("ocr needs the input file", -32602)
    if any(not isinstance(inputs.get(k), str | None) for k in ("format", "output")):
        raise Failure("format and output must be strings", -32602)
    base = (os.environ.get(client.URL_VAR) or DEFAULT_URL).rstrip("/")
    net.check_url(base, client.URL_VAR)
    _, path = check(inputs, ctx.cwd)
    _, image = read_source(name, ctx.in_dir, ctx.work)
    pages = [image]
    ui.bar(None)
    with kitfiles.Outputs() as outputs:  # a failure or a cancel leaves no file of this run behind
        texts = cancel.run_worker(read_all, (base, pages, ctx.call), ctx.call, "ocr")
        outputs.publish([(path, "\n\n".join(t.strip("\n") for t in texts) + "\n")], ctx.call)
    ui.bar(100, done=True)
    ui.say("info", f"saved {os.path.basename(path)} ({len(pages)} page(s))")
    return {"files": [path], "pages": len(pages)}
