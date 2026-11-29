"""The write command: checks the inputs, asks the model once through llm.chat and publishes the Markdown file."""

import os

from dock_plugin import cancel, files, llm, ui
from dock_plugin.cancel import Failure

from .check import LENGTHS, check, system_prompt
from .render import to_markdown

NUM_CTX = 8192  # the model's context for the call (the longest story is about 3000 words)
MAX_PROMPT = 2000


def run(inputs, ctx):
    prompt = inputs.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip():
        raise Failure("write needs the input prompt", -32602)
    if len(prompt) > MAX_PROMPT:
        raise Failure(f"prompt must be at most {MAX_PROMPT} characters", -32602)
    if any(not isinstance(inputs.get(k), str | None) for k in ("audience", "length", "output")):
        raise Failure("audience, length and output must be strings", -32602)
    audience, length, path = check(inputs, ctx.cwd)
    _, low, high = LENGTHS[length]
    system = system_prompt(audience, length)
    ui.bar(None)
    with files.Outputs() as outputs:  # a failure or a cancel leaves no file of this run behind
        answer = cancel.run_worker(lambda: llm.chat(ctx, system, prompt.strip(), num_ctx=NUM_CTX), (), ctx.call,
                                   "story")
        markdown, words = to_markdown(answer["content"], prompt)
        if markdown is None:
            raise Failure("the model wrote no story text")
        markdown = markdown.encode("utf-8", "replace").decode()  # a lone surrogate becomes ?
        if not low <= words <= high:
            ui.say("warning", f"the story has {words} words, outside the expected {low}-{high}")
        outputs.publish([(path, markdown)], ctx.call)
    name = os.path.basename(path)
    ui.bar(100, done=True)
    ui.say("info", f"saved {name} ({words} words)")
    return {"files": [path], "words": words}
