"""The find command: checks the inputs, searches in a worker thread, prints the passages and saves them."""

import os

from files import load, walk
from files.skip import Saved, Skip
from plugkit import cancel, env, files, ui
from plugkit.cancel import Cancelled, Failure
from text import search, show

MAX_QUERY = 2_000  # characters
ROW_TEXT = 300  # characters of a passage in the rows for the list screen
MAX_SHOWN = 20  # the largest --max
MAX_LISTED = 10  # skipped files named one by one
MAX_PASSAGES = 1_000_000  # of one run: with MAX_TEXT, what keeps the plugin under about 1 GB
MAX_TEXT = 150_000_000  # UTF-8 bytes of passages and places in one run: PDF and Word files can expand a lot
BATCH = 1000  # passages indexed between two looks for a cancel
DEFAULT_MAX_FILES = 2_000
DEFAULT_MAX_BYTES = 20_000_000  # of one file
FILES_VAR = "DOCK_FIND_MAX_FILES"
BYTES_VAR = "DOCK_FIND_MAX_BYTES"
TYPES = f"{', '.join(load.SUFFIXES[:-1])} and {load.SUFFIXES[-1]}"


def target_path(output, cwd):
    """The path of the saved results, which must not exist yet; None without --output. Raises Failure."""
    if not output:
        return None
    name = files.plain_name(output, "output")
    path = os.path.join(cwd, name if name.endswith(".md") else f"{name}.md")
    files.Outputs.check([path])
    return path


def _report(skipped, others, saved):
    for name, reason in skipped[:MAX_LISTED]:
        ui.say("warn", f"skipped {show.one_line(name)}: {reason}")
    if len(skipped) > MAX_LISTED:
        ui.say("warn", f"and {len(skipped) - MAX_LISTED} more")
    if saved:
        ui.say("info", f"{saved} file{'' if saved == 1 else 's'} saved by find not searched")
    if others:
        ui.say("info", f"{others} file{' of another type' if others == 1 else 's of other types'} not searched")


def find(query, only, count, limits, target, ctx, outputs):
    """Runs in a thread: reads the files, prints the best passages and saves them. Returns the outputs dict.
    Raises Failure (told to the user) or Cancelled."""

    def check():
        if ctx.call.cancelled():
            raise Cancelled()

    root = ctx.in_dir or ctx.work
    max_files, max_bytes = limits
    listed, skipped, others = walk.find(root, only, ctx.work, max_files, max_bytes, check)
    index, paths, saved = search.Index(), {}, 0
    count_passages = size = 0
    for found in listed:
        check()
        try:
            passages = load.load(found, ctx.call)
        except Saved:
            saved += 1
            continue
        except Skip as e:
            skipped.append((found.shown, str(e)))
            continue
        count_passages += len(passages)
        size += sum(len(f"{p.place}{p.text}".encode("utf-8", "replace")) for p in passages)
        if count_passages > MAX_PASSAGES or size > MAX_TEXT:
            raise Failure("the files hold more text than one run can search: choose a smaller folder or use --path")
        paths[found.shown] = found.path
        for start in range(0, len(passages), BATCH):
            check()
            index.add(passages[start:start + BATCH])
    check()
    _report(skipped, others, saved)
    if not paths:
        raise Failure(f"no file could be searched: find reads {TYPES} files")
    best = index.best(query, count)
    result = {"found": bool(best), "files": list(dict.fromkeys(paths[p.file] for p in best))}
    if target:
        body = show.document(query, best).encode("utf-8", "replace")  # a lone surrogate becomes ?
        outputs.publish([(target, body)], ctx.call)
        result["file"] = target
    check()
    ui.notify("output", text=show.screen(best))
    # the name stays as it is: a changed one could be that of another file, which a click would open
    ui.rows("passages", ["Path", "Place", "Text"],
            [[p.file, p.place, " ".join(p.text.split())[:ROW_TEXT]] for p in best])
    if target:
        ui.say("info", f"saved {os.path.basename(target)}")
    return result


def run(inputs, ctx):
    """The find command. Everything about the inputs is checked before a file is read."""
    query, only, output = inputs.get("query"), inputs.get("path"), inputs.get("output")
    count = inputs.get("max")
    if not isinstance(query, str):
        raise Failure("find needs the input query", -32602)
    if not isinstance(only, str | None) or not isinstance(output, str | None):
        raise Failure("path and output must be strings", -32602)
    if only == "":
        raise Failure("path must not be empty")
    if count is None:
        count = search.COUNT
    if type(count) is not int:
        raise Failure("max must be a whole number", -32602)
    if not any(c.isalnum() for c in query):
        raise Failure("the query needs a letter or digit")
    if len(query) > MAX_QUERY:
        raise Failure(f"the query is longer than {MAX_QUERY} characters")
    if not 1 <= count <= MAX_SHOWN:
        raise Failure(f"max must be from 1 to {MAX_SHOWN}")
    if not (ctx.in_dir or ctx.work):
        raise Failure("find needs the in folder (the host sent no in_dir)")
    target = target_path(output, ctx.cwd)
    limits = (env.positive_int(FILES_VAR, DEFAULT_MAX_FILES), env.positive_int(BYTES_VAR, DEFAULT_MAX_BYTES))
    with files.Outputs() as outputs:  # a failure or a cancel leaves no file of this run behind
        return cancel.run_worker(find, (query, only, count, limits, target, ctx, outputs), ctx.call, "find")
