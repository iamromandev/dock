"""The ocr command: checks the inputs, reads each page through the server and publishes the Markdown file."""

import os

from clients import client
from files import pages
from files.source import read_source
from plugkit import cancel, net, ui
from plugkit import files as kitfiles
from plugkit.cancel import Failure
from text.plain import to_text

from .check import check

DEFAULT_URL = "http://host.docker.internal:7863"


def read_all(base, source, call):
    """Runs in a thread: renders and reads one page at a time, with progress bars. Returns the Markdown of each page."""
    out = []
    for page in source:
        out.append(client.read(base, page, call))
        if len(out) < source.count and not call.cancelled():
            ui.bar(min(99, int(len(out) / source.count * 100)))
    return out


def run(inputs, ctx):
    name = inputs.get("file")
    if not isinstance(name, str) or not name:
        raise Failure("ocr needs the input file", -32602)
    if any(not isinstance(inputs.get(k), str | None) for k in ("format", "output")):
        raise Failure("format and output must be strings", -32602)
    base = (os.environ.get(client.URL_VAR) or DEFAULT_URL).rstrip("/")
    net.check_url(base, client.URL_VAR)
    fmt, path = check(inputs, ctx.cwd)
    kind, data = read_source(name, ctx.in_dir, ctx.work)
    source = pages.load(kind, data, os.path.basename(name), ctx.work, ctx.call)
    ui.bar(None)
    with kitfiles.Outputs() as outputs:  # a failure or a cancel leaves no file of this run behind
        texts = cancel.run_worker(read_all, (base, source, ctx.call), ctx.call, "ocr")
        body = "\n\n".join(t.strip("\n") for t in texts)
        if fmt == "txt":
            body = to_text(body)
        if not body.strip():
            raise Failure(f"no text found in {os.path.basename(name)}")
        outputs.publish([(path, body + "\n")], ctx.call)
    ui.bar(100, done=True)
    ui.say("info", f"saved {os.path.basename(path)} ({source.count} page(s))")
    return {"files": [path], "pages": source.count}
