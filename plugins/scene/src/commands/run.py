"""The scene command: checks the inputs, reads the story, splits it into sentences, asks the model to group them
into scenes and publishes the checked JSON file."""

import json
import os
import re
import stat

from plugkit import cancel, env, files, ui
from plugkit.cancel import Cancelled, Failure
from scenes import model
from scenes.build import MAX_SCENES, build
from text.story import MAX_CHARS, plain, sentences

DEFAULT_MAX_BYTES = 65_536
MAX_VAR = "DOCK_SCENE_MAX_BYTES"
SUFFIXES = (".md", ".txt")


def resolve_source(name, in_dir, work):
    """The absolute path of the file: inside the in folder (or the flow's work folder), and not a symlink.
    Raises Failure."""
    base = in_dir or work
    if not base:
        raise Failure("scene needs the in folder (the host sent no in_dir)")
    if "\0" in name or "\0" in base or (work and "\0" in work):
        raise Failure("file must be a file name without NUL characters")
    joined = os.path.join(base, name)
    if os.path.islink(joined):
        raise Failure("file must not be a symbolic link")
    real = os.path.realpath(joined)
    roots = [os.path.realpath(r) for r in (in_dir, work) if r]
    if not any(files.inside(real, r) for r in roots):
        raise Failure("file must be inside the in folder")
    return real


def read_file(path, name, limit):
    """The bytes of a regular file of at most `limit` bytes. Raises Failure."""
    try:
        # O_NONBLOCK: opening a FIFO must not wait for a writer; O_NOFOLLOW: no symlink swapped in after the check
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    except OSError as e:
        raise Failure(f"cannot read {name}: {e.strerror or e}") from None
    with os.fdopen(fd, "rb") as fh:
        if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
            raise Failure(f"{name} is not a file in the in folder")
        raw = fh.read(limit + 1)
    if len(raw) > limit:
        raise Failure(f"file is larger than {limit} bytes")
    return raw


def target_path(output, source_name, cwd):
    """The path of the scene file, which must not exist yet. Raises Failure."""
    if output is None or output == "":
        try:
            stem = files.plain_name(os.path.splitext(source_name)[0], "name")
        except Failure:
            stem = "story"
        if not stem:
            stem = "story"
        filename = f"{stem}.scenes.json"
    else:
        output = files.plain_name(output, "output")
        filename = output if output.endswith(".json") else f"{output}.json"
    path = os.path.join(cwd, filename)
    files.Outputs.check([path])
    return path


def numbered(parts):
    """"S1: ..." lines, each sentence on one line."""
    return "\n".join(f"S{i}: {re.sub(r'\s+', ' ', s).strip()}" for i, s in enumerate(parts, 1))


def plan_scenes(text, name, count, ctx):
    """Runs in a thread: cleans and splits the text, asks the model and builds the document. Raises Failure or
    Cancelled."""
    text = plain(text)
    if not text.strip():
        raise Failure(f"{name} has no story text")
    if len(text) > MAX_CHARS:
        raise Failure(f"the story has {len(text)} characters; at most {MAX_CHARS} are allowed")
    parts = sentences(text)
    if count is not None and count > len(parts):
        raise Failure(f"the story has only {len(parts)} sentences, so it cannot make {count} scenes")
    answer = model.ask(ctx, numbered(parts), count, len(parts))
    return build(answer, parts, name)


def run(inputs, ctx):
    """The scene command. An unexpected error is told by its type only (it might quote the story)."""
    try:
        return checked_run(inputs, ctx)
    except (Cancelled, Failure):
        raise
    except Exception as e:
        ui.say("error", f"scene failed: {type(e).__name__}")
        raise Failure(f"internal error: {type(e).__name__}", -32603) from None


def checked_run(inputs, ctx):
    if not isinstance(inputs.get("file"), str) or not inputs["file"]:
        raise Failure("scene needs the input file", -32602)
    if not isinstance(inputs.get("output"), str | None):
        raise Failure("output must be a string", -32602)
    count = inputs.get("scenes")
    if count is not None and (not isinstance(count, int) or isinstance(count, bool) or not 1 <= count <= MAX_SCENES):
        raise Failure(f"scenes must be a whole number from 1 to {MAX_SCENES}", -32602)
    name = os.path.basename(inputs["file"].rstrip("/")) or "story"
    if os.path.splitext(name)[1].lower() not in SUFFIXES:
        raise Failure(f"unsupported file type: use one of {', '.join(SUFFIXES)}")
    limit = env.positive_int(MAX_VAR, DEFAULT_MAX_BYTES)
    raw = read_file(resolve_source(inputs["file"], ctx.in_dir, ctx.work), name, limit)
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise Failure(f"{name} is not valid UTF-8 text") from None
    text = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    if not text.strip():
        raise Failure(f"{name} has no story text")
    if len(text) > MAX_CHARS:
        raise Failure(f"the story has {len(text)} characters; at most {MAX_CHARS} are allowed")
    target = target_path(inputs.get("output"), name, ctx.cwd)
    ui.bar(None)
    with files.Outputs() as outputs:  # a failure or a cancel leaves no file of this run behind
        doc = cancel.run_worker(plan_scenes, (text, name, count, ctx), ctx.call, "scene")
        body = json.dumps(doc, indent=2, ensure_ascii=False).encode("utf-8", "replace").decode() + "\n"
        outputs.publish([(target, body)], ctx.call)
    total = len(doc["scenes"])
    ui.bar(100, done=True)
    ui.say("info", f"saved {os.path.basename(target)} ({total} scene{'' if total == 1 else 's'})")
    return {"file": target, "scenes": total}
