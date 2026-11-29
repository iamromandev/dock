"""The translate command: checks the inputs, reads the file, asks the model and publishes the translated copy."""

import os
import re
import stat

from dock_plugin import cancel, env, files, rpc, ui
from dock_plugin.cancel import Cancelled, Failure

from . import client, subs
from .text import decode
from .translate import translate_cues, translate_markdown, translate_text

DEFAULT_URL = "http://host.docker.internal:11434"
DEFAULT_MODEL = "qwen2.5:7b"
DEFAULT_MAX_BYTES = 5_000_000
MAX_VAR = "DOCK_TRANSLATE_MAX_BYTES"
SUFFIXES = (".txt", ".md", ".srt", ".vtt")
LANGUAGE = re.compile(r"[A-Za-z][A-Za-z -]{0,39}")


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



def target_path(output, source_name, to, cwd):
    """The path of the translated file, which must not exist yet. Raises Failure."""
    stem, suffix = os.path.splitext(source_name)
    if output:
        filename = files.plain_name(output, "output")
        if not filename.lower().endswith(suffix.lower()) or filename.lower() == suffix.lower():
            raise Failure(f"output must be a name ending in {suffix}")
    else:
        if not stem or stem in (".", "..") or len(stem.encode()) > 150:
            stem = "translation"
        filename = f"{stem}.{re.sub(r'[ -]+', '-', to.lower())[:20]}{suffix}"
    path = os.path.join(cwd, filename)
    files.Outputs.check([path])
    return path


def translate_file(translate, target, name, unit, call, outputs):
    """Runs in a thread: translates, publishes the file and returns the outputs dict. Raises Failure or Cancelled.
    An unexpected error is told by its type only (it might quote the text)."""
    try:
        def tick(done, total):
            ui.bar(min(99, done * 100 // total) if total else 0, message=f"{done}/{total} {unit}s")

        ui.bar(0)
        body, units = translate(tick)
        body = body.encode("utf-8", "replace").decode()  # a lone surrogate becomes ?
        outputs.publish([(target, body)], call)
    except (Cancelled, Failure):
        raise
    except Exception as e:
        raise Failure(f"internal error: {type(e).__name__}", -32603) from None
    ui.bar(100, done=True)
    ui.say("info", f"translated {units} {unit}s to {os.path.basename(target)}")
    return {"files": [target], "units": units}


def run(inputs, ctx):
    """The translate command. An unexpected error is told by its type only (it might quote the text), as -32603."""
    try:
        return checked_run(inputs, ctx)
    except (Cancelled, Failure):
        raise
    except Exception as e:
        ui.say("error", f"translate failed: {type(e).__name__}")
        raise Failure(f"internal error: {type(e).__name__}", -32603) from None


def checked_run(inputs, ctx):
    file = rpc.require_str(inputs, "file")
    to = rpc.require_str(inputs, "to")
    source = rpc.optional_str(inputs, "from")
    output = rpc.optional_str(inputs, "output")
    base = (os.environ.get("DOCK_TRANSLATE_URL") or DEFAULT_URL).rstrip("/")
    model = os.environ.get("DOCK_TRANSLATE_MODEL") or DEFAULT_MODEL
    name = os.path.basename(file.rstrip("/")) or "document"
    client.check_url(base)
    for key, value in (("to", to), ("from", source)):
        if value is not None and not LANGUAGE.fullmatch(value):
            raise Failure(f"--{key} must be a language name: letters, spaces and hyphens, at most 40 characters")
    suffix = os.path.splitext(name)[1].lower()
    if suffix not in SUFFIXES:
        raise Failure(f"unsupported file type: use one of {', '.join(SUFFIXES)}")
    target = target_path(output, name, to, ctx.cwd)
    limit = env.positive_int(MAX_VAR, DEFAULT_MAX_BYTES)
    path = files.resolve_source(file, ctx.in_dir, ctx.work, "translate")
    text = decode(read_file(path, name, limit))
    if suffix == ".md":
        text = text.removeprefix("\ufeff")  # the text keeps its own line endings and spacing
        if not text.strip():
            raise Failure("nothing to translate")
        unit, doc, final_newline = "chunk", None, False
    elif suffix == ".txt":
        text = text.removeprefix("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
        final_newline = text.endswith("\n")
        text = text.strip()
        if not text:
            raise Failure("nothing to translate")
        unit, doc = "chunk", None
    else:
        final_newline = False
        doc = subs.parse(text, suffix == ".vtt", name)
        if not any(isinstance(i, subs.Cue) and i.sendable for i in doc.items):
            raise Failure("nothing to translate")
        unit = "cue"

    def ask_with(call):
        def ask(system, part):
            answer, reason = client.post(base, model, system, part, call)
            if reason == "length":
                raise Failure("the model's answer was cut off; nothing was written")
            return answer

        return ask

    def translate(tick):
        ask = ask_with(ctx.call)
        if doc is None:
            body, units = (translate_markdown if suffix == ".md" else translate_text)(text, to, source, ask, tick)
            return body + "\n" * final_newline, units
        units = translate_cues(doc, to, source, ask, tick)
        return subs.render(doc), units

    with files.Outputs() as outputs:  # a failure or a cancel leaves no file of this run behind
        return cancel.run_worker(translate_file, (translate, target, name, unit, ctx.call, outputs), ctx.call,
                                 "translate")
