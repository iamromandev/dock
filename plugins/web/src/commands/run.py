"""The web command: fetches the page, extracts its content, and writes it as Markdown into the out folder."""

import functools
import os
import threading

from files import output
from net.address import check_url
from net.fetch import fetch, settings
from plugkit import cancel, rpc, ui
from plugkit.cancel import Failure
from text.decode import decode
from text.extract import extract, render

EXTRACT_SECONDS = 30  # a fixed limit, not what is left of DOCK_WEB_TIMEOUT: extraction is CPU work on a page already fetched


def bounded(seconds, fn, *args):
    """fn(*args) in a thread of its own, for at most `seconds`; Failure after that (the thread is left behind, a daemon).
    Meant to run inside cancel.run_worker, so a cancel returns at once and the deadline ends a stuck extraction."""
    result: list = []

    def work():
        try:
            result.append((True, fn(*args)))
        except BaseException as e:
            result.append((False, e))

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    thread.join(seconds)
    if not result:
        raise Failure(f"web: extracting took longer than {seconds:g} s")
    ok, value = result[0]
    if not ok:
        raise value
    return value


def run(inputs, ctx):
    url = rpc.require_str(inputs, "url")
    name = rpc.optional_str(inputs, "out") or None
    links, images = not inputs.get("no_links"), not inputs.get("no_images")
    allow_private, max_bytes, timeout = settings()
    target = check_url(url)
    output.stem_for(None, target, name)  # a bad -o name fails before anything is fetched
    ui.say("info", f"fetching {target.host}…")
    get = functools.partial(fetch, target.url, ctx.call, allow_private=allow_private, max_bytes=max_bytes, timeout=timeout)
    page = cancel.run_worker(get, (), ctx.call, "web")
    ui.say("info", "extracting…")
    html = decode(page.body, page.charset)
    doc = cancel.run_worker(bounded, (EXTRACT_SECONDS, extract, html, page.final_url, links, images), ctx.call, "web")
    final_target = check_url(page.final_url)
    text = render(doc, page.final_url, final_target.host)
    stem = output.stem_for(doc.title, final_target, name)
    final = output.pick_name(ctx.cwd, stem)
    part, fd = output.make_part(ctx.cwd, final)
    try:
        output.write_part(fd, text)
        final = output.publish(part, final, ctx.call, ctx.cwd, stem)
    except BaseException:
        output.remove(part)
        raise
    out = os.path.basename(final)
    ui.say("info", f"wrote {out} ({len(text.split())} words)")
    return {"file": out}
