"""The thumbnail command: checks the inputs, has the model write what is missing, gets the picture from the image
server, draws the title on it and publishes the PNG."""

import os
import re
import unicodedata

from clients import client
from plugkit import cancel, files, llm, net, ui
from plugkit.cancel import Cancelled, Failure
from thumb import ask, compose

DEFAULT_URL = "http://host.docker.internal:7860"
URL_VAR = "DOCK_IMAGE_URL"
NUM_CTX = 8192
NAME_TRIES = 5
MAX_SLUG = 50
MAX_SEED = 2**32 - 1
NO_GLYPHS = "the title uses characters the font cannot draw; use --no-text or a Latin-script --title"


def slug(text):
    """Lowercase ASCII words of `text` joined by '-', at most MAX_SLUG characters."""
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    return "-".join(re.findall(r"[a-z0-9]+", ascii_text))[:MAX_SLUG].strip("-")


def default_name(text):
    words = slug(text)
    return f"thumbnail-{words}.png" if words else "thumbnail.png"


def free_name(cwd, name):
    """`name`, or name-2.png, name-3.png ... : the first one that does not exist in cwd."""
    stem, ext = os.path.splitext(name)
    n = 1
    while os.path.lexists(os.path.join(cwd, name)):
        n += 1
        name = f"{stem}-{n}{ext}"
    return name


def name_taken(e):
    """True when `e` is plugkit's refusal to publish over an existing file: Outputs.one raises Failure(f"{name}
    already exists"); plugkit has no code for it, so the message is all there is to match."""
    return "already exists" in str(e)


def check_options(inputs):
    """(format, title or None, prompt or None, no_text, seed or None, output or None). Raises Failure."""
    fmt = inputs.get("format")
    if fmt is None:
        fmt = "youtube"
    if fmt not in compose.SIZES:
        raise Failure(f"format must be one of {', '.join(compose.SIZES)}", -32602)
    title, prompt = inputs.get("title"), inputs.get("prompt")
    title = None if title is None else ask.check_text(title, "title", ask.MAX_TITLE)
    prompt = None if prompt is None else ask.check_text(prompt, "prompt", ask.MAX_PROMPT)
    no_text = inputs.get("no_text", False)
    if not isinstance(no_text, bool):
        raise Failure("no_text must be true or false", -32602)
    seed = inputs.get("seed")
    if seed is not None and (type(seed) is not int or not 0 <= seed <= MAX_SEED):
        raise Failure(f"seed must be a whole number from 0 to {MAX_SEED}", -32602)
    output = inputs.get("output")
    if output in (None, ""):
        output = None
    else:
        if not isinstance(output, str):
            raise Failure("output must be a string", -32602)
        output = files.plain_name(output, "output")
        if not output.lower().endswith(".png"):
            raise Failure("output must end in .png", -32602)
    return fmt, title, prompt, no_text, seed, output


def produce(plan, ctx):
    """Runs in a thread: the model's part, the picture, the drawing and the publishing. Returns the outputs dict.
    Raises Failure or Cancelled."""
    fmt, kind, text, title, prompt, no_text, seed, output, stem = plan
    generated, final = compose.SIZES[fmt]
    need_title = title is None and not no_text and kind == "file"
    need_prompt = prompt is None
    if need_title or need_prompt:
        ui.bar(0, message="asking the model")

        def chat(system, message):
            return llm.chat(ctx, system, message, num_ctx=NUM_CTX)["content"]

        got = ask.ask(chat, text, need_prompt, need_title)
        prompt = got.get("prompt", prompt)
        title = got.get("title", title)
    if not no_text and not compose.can_draw(title):
        raise Failure(NO_GLYPHS)
    body = {"prompt": prompt, "width": generated[0], "height": generated[1]}
    if seed is not None:
        body["seed"] = seed

    def on_step(step, steps):
        if not ctx.call.cancelled():
            ui.bar(10 + min(80, step / steps * 80), message="generating the picture")

    ui.bar(10, message="generating the picture")
    base = (os.environ.get(URL_VAR) or DEFAULT_URL).rstrip("/")
    data, used = client.fetch(base, body, ctx.call, on_step, client.TIMEOUT)
    if ctx.call.cancelled():
        raise Cancelled()
    img = compose.fit(data, generated, final)
    if not no_text:
        img = compose.draw(img, title, fmt)
    png = compose.encode(img)
    named = title or stem
    for attempt in range(NAME_TRIES):
        path = os.path.join(ctx.cwd, output or free_name(ctx.cwd, default_name(named)))
        try:
            with files.Outputs() as out:
                out.publish([(path, png)], ctx.call)
            break
        except Failure as e:
            # a default name taken by someone else since it was chosen: choose again
            if output or not name_taken(e) or attempt == NAME_TRIES - 1:
                raise
    ui.bar(100, done=True)
    ui.say("info", f"saved {os.path.basename(path)} (seed {used})")
    return {"files": [path], "seed": used}


def run(inputs, ctx):
    kind, text = ask.source(inputs.get("source"), ctx.in_dir, ctx.work)
    fmt, title, prompt, no_text, seed, output = check_options(inputs)
    if kind == "title" and title is None:
        title = text
    if output:
        files.Outputs.check([os.path.join(ctx.cwd, output)])
    if not no_text and title is not None and not compose.can_draw(title):
        raise Failure(NO_GLYPHS)
    net.check_url((os.environ.get(URL_VAR) or DEFAULT_URL).rstrip("/"), URL_VAR)
    stem = os.path.splitext(os.path.basename(inputs["source"].strip()))[0] if kind == "file" else ""
    plan = (fmt, kind, text, title, prompt, no_text, seed, output, stem)
    return cancel.run_worker(produce, (plan, ctx), ctx.call, "thumbnail")
