"""The news command: checks the options, searches the news, has the model write a digest and saves it."""

import os
import re
from datetime import UTC, datetime

from digest.render import default_name, render
from digest.write import DigestError, digest
from plugkit import files, llm, ui
from plugkit.cancel import Failure, run_worker
from search import searx
from search.pick import pick, undated

MAX_TOPIC = 200
DEFAULT_SINCE = "24h"
DEFAULT_MAX = 20
MIN_HOURS, MAX_HOURS = 1, 7 * 24
MIN_RESULTS, MAX_RESULTS = 1, 30
NUM_CTX = 8192
NAME_TRIES = 5
SINCE = re.compile(r"([0-9]{1,4})([hd])")


def check_topic(value):
    """The topic. Raises Failure when it is blank, too long or has non-printable characters."""
    if not isinstance(value, str) or not value.strip():
        raise Failure("topic must not be blank", -32602)
    if len(value) > MAX_TOPIC:
        raise Failure(f"topic is longer than {MAX_TOPIC} characters", -32602)
    if not value.isprintable():
        raise Failure("topic must have printable characters only", -32602)
    return value.strip()


def parse_since(value):
    """The window in hours. Raises Failure unless it is <n>h or <n>d from 1h to 7d."""
    m = SINCE.fullmatch(value) if isinstance(value, str) else None
    if m is None:
        raise Failure("since must look like 24h or 3d", -32602)
    hours = int(m.group(1)) * (24 if m.group(2) == "d" else 1)
    if not MIN_HOURS <= hours <= MAX_HOURS:
        raise Failure("since must be from 1h to 7d", -32602)
    return hours


def check_max(value):
    """The number of results. Raises Failure unless it is a whole number from 1 to 30."""
    if type(value) is not int or not MIN_RESULTS <= value <= MAX_RESULTS:
        raise Failure(f"max must be a whole number from {MIN_RESULTS} to {MAX_RESULTS}", -32602)
    return value


def check_output(value):
    """The -o name, or None. Raises Failure unless it is a plain file name."""
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise Failure("output must be a string", -32602)
    return files.plain_name(value, "output")


def free_name(cwd, name):
    """`name`, or name-2.md, name-3.md ... : the first one that does not exist in cwd."""
    stem, ext = os.path.splitext(name)
    n = 1
    while os.path.lexists(os.path.join(cwd, name)):
        n += 1
        name = f"{stem}-{n}{ext}"
    return name


def no_news(topic, since, unresponsive, undated=0):
    text = f'no news for "{topic}" in the last {since}'
    if undated:
        text += f" ({undated} results had no date)"
    if unresponsive:
        text += f" (engines not answering: {', '.join(unresponsive)})"
    return Failure(text)


def produce(topic, since, hours, count, output, ctx):
    """Runs in a thread: search, pick, digest, write. Returns the outputs dict. Raises Failure."""
    now = datetime.now(UTC)
    ui.bar(0, message="searching")
    try:
        found = searx.search(searx.base_url(), topic, hours)
    except searx.SearchError as e:
        raise Failure(str(e)) from None
    items = pick(found.items, now, hours, count)
    if not items:
        raise no_news(topic, since, found.unresponsive, undated(found.items))

    def chat(system, text):
        return llm.chat(ctx, system, text, num_ctx=NUM_CTX)["content"]

    ui.bar(30, message="writing the digest")
    try:
        body, removed = digest(chat, topic, items)
    except DigestError as e:
        raise Failure(str(e)) from None
    if removed:
        ui.say("warn", f"removed {removed} citation(s) the model made up")
    text = render(topic, items, body, hours, now)
    for attempt in range(NAME_TRIES):
        path = os.path.join(ctx.cwd, output or free_name(ctx.cwd, default_name(topic, now)))
        try:
            with files.Outputs() as out:
                out.publish([(path, text)], ctx.call)
            break
        except Failure as e:
            # a default name taken by someone else since it was chosen: choose again
            if output or "already exists" not in str(e) or attempt == NAME_TRIES - 1:
                raise
    ui.bar(100, done=True)
    ui.say("info", f"saved {os.path.basename(path)} ({len(items)} stories)")
    return {"files": [path], "stories": len(items)}


def run(inputs, ctx):
    topic = check_topic(inputs.get("topic"))
    since = inputs.get("since", DEFAULT_SINCE)
    hours = parse_since(since)
    count = check_max(inputs.get("max", DEFAULT_MAX))
    output = check_output(inputs.get("output"))
    if output:
        files.Outputs.check([os.path.join(ctx.cwd, output)])
    return run_worker(produce, (topic, since, hours, count, output, ctx), ctx.call, "news")
