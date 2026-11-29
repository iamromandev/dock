"""The write command: checks the inputs, streams the story from the model and publishes the Markdown file."""

import os
import time

from dock_plugin import cancel, files, net, ui
from dock_plugin.cancel import Failure

from . import client
from .check import LENGTHS, check, system_prompt
from .render import to_markdown

DEFAULT_URL = "http://host.docker.internal:11434"
DEFAULT_MODEL = "qwen2.5:7b"
BAR_EVERY = 0.2  # seconds between progress bars
MAX_PROMPT = 2000


def stream_story(base, body, target, call, timeout):
    """Runs in a thread: streams the story, with throttled progress bars. Returns (text, done_reason)."""
    last_bar = 0.0

    def on_text(text):
        nonlocal last_bar
        now = time.monotonic()
        if now - last_bar >= BAR_EVERY and not call.cancelled():
            last_bar = now
            ui.bar(min(99, int(len(text.split()) / target * 100)))

    return client.fetch(base, body, call, on_text, timeout)


def run(inputs, ctx):
    prompt = inputs.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip():
        raise Failure("write needs the input prompt", -32602)
    if len(prompt) > MAX_PROMPT:
        raise Failure(f"prompt must be at most {MAX_PROMPT} characters", -32602)
    if any(not isinstance(inputs.get(k), str | None) for k in ("audience", "length", "output")):
        raise Failure("audience, length and output must be strings", -32602)
    audience, length, path = check(inputs, ctx.cwd)
    base = (os.environ.get("DOCK_STORY_URL") or DEFAULT_URL).rstrip("/")
    net.check_url(base, "DOCK_STORY_URL")
    timeout = client.read_timeout()
    model = os.environ.get("DOCK_STORY_MODEL") or DEFAULT_MODEL
    target, low, high = LENGTHS[length]
    body = {
        "model": model,
        "messages": [{"role": "system", "content": system_prompt(audience, length)},
                     {"role": "user", "content": prompt.strip()}],
        "stream": True,
        "options": {"num_predict": high * 2},
    }
    ui.bar(None)
    with files.Outputs() as outputs:  # a failure or a cancel leaves no file of this run behind
        text, reason = cancel.run_worker(stream_story, (base, body, target, ctx.call, timeout), ctx.call, "story")
        if reason == "length":
            ui.say("warning", "the model hit its length limit, so the story may be cut off")
        markdown, words = to_markdown(text, prompt)
        if markdown is not None:
            markdown = markdown.encode("utf-8", "replace").decode()  # a lone surrogate becomes ?
        if markdown is None:
            raise Failure("the model wrote no story text")
        if not low <= words <= high:
            ui.say("warning", f"the story has {words} words, outside the expected {low}-{high}")
        outputs.publish([(path, markdown)], ctx.call)
    name = os.path.basename(path)
    ui.bar(100, done=True)
    ui.say("info", f"saved {name} ({words} words)")
    return {"files": [path], "words": words}
