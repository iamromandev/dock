"""The picture command: finds the images, gives each to a child process and reports what became of them."""

import dataclasses
import os
import time

from commands.options import USAGE, parse, split_out
from files import sources
from files.results import Results
from plugkit import cancel, env, ui
from plugkit.cancel import Cancelled, Failure
from work import child
from work.child import NotDone, amount

FILES_VAR = "DOCK_PICTURE_MAX_FILES"
DEFAULT_MAX_FILES = 2_000
MOST_FILES = 10_000  # rows of one table, which the host drops when it has more
MAX_LISTED = 10  # images named one by one when they are not done
BAR_EVERY = 0.2  # seconds between two changes of the bar
EXTENSIONS = {"JPEG": "jpg", "PNG": "png", "WEBP": "webp", "AVIF": "avif"}
DONE = {"convert": "converted", "resize": "resized", "compress": "compressed", "crop": "cropped", "rotate": "rotated",
        "strip": "clean"}  # what a new folder's name ends in, and a file's, but for `convert`


@dataclasses.dataclass(frozen=True)
class Plan:
    """Where the results of a run go."""
    folder: str | None = None  # the new folder they all go into
    name: str | None = None  # the name of the only result, without its extension
    extension: str | None = None  # as typed with -o, for the only result
    suffix: str = ""  # added to the original's name


def _count(number, one, many):
    return f"{number} {one if number == 1 else many}"


def _total(images, skipped):
    """How many images the run is about: a folder that was left out is none."""
    return len(images) + sum(reason not in sources.OF_FOLDERS for _, reason in skipped)


def _plan(request, folder_name, has_folder, total):
    """The Plan for `total` images. A new folder is made for a folder's images, or when -o names several images."""
    if folder_name is not None:
        return Plan(folder=request.out or f"{folder_name}-{DONE[request.action]}")
    if has_folder and not request.out:
        raise Failure("picture: a folder together with anything else needs -o, the name of the new folder for the results",
                      USAGE)
    if request.out and (has_folder or total > 1):
        return Plan(folder=request.out)
    if request.out:
        name, extension = split_out(request.out)
        return Plan(name=name, extension=extension or None)
    return Plan(suffix="" if request.action == "convert" else f"-{DONE[request.action]}")


class Progress:
    """The bar. A change that comes too soon after the last one is held back until a later `tick`."""

    def __init__(self, total):
        self.total = total
        self.held: tuple[int, str] | None = None  # images done, the one in work
        self.shown_at: float | None = None

    def now(self, number, shown):
        self.held = number, shown
        self.tick()

    def tick(self):
        if self.held is None or (self.shown_at is not None and time.monotonic() - self.shown_at < BAR_EVERY):
            return
        number, shown = self.held
        ui.bar(100 * number // self.total, message=f"{number} of {self.total} done, now {shown}")
        self.held, self.shown_at = None, time.monotonic()


def _each(images, skipped, do):
    """[(source, what `do` gave for it)], with progress. The ones that are not done go to `skipped`. `do` also gets
    a function to call now and then while it works."""
    done, progress = [], Progress(len(images))
    for number, source in enumerate(images):
        progress.now(number, source.shown)
        try:
            done.append((source, do(source, progress.tick)))
        except NotDone as e:
            skipped.append((source.shown, str(e)))
    if images:
        ui.bar(100, message=f"{len(images)} of {len(images)} done", done=True)
    return done


def _report(done, skipped, others, nothing):
    """Names what was not done. Raises Failure with `nothing` when that is everything."""
    if not done and len(skipped) == 1:
        raise Failure(f"picture: {skipped[0][0]}: {skipped[0][1]}")
    for shown, reason in skipped[:MAX_LISTED]:
        ui.say("warn", f"{shown}: {reason}")
    if len(skipped) > MAX_LISTED:
        ui.say("warn", f"and {len(skipped) - MAX_LISTED} more not done")
    if others:
        ui.say("info", f"{_count(others, 'file of another type', 'files of other types')} not used")
    if not done:
        raise Failure(f"picture: {nothing if skipped else 'no images found'}")


def _notes(done):
    """Says what changed that the user may not expect: once for each kind, not for each of hundreds of images."""
    for code, text in child.NOTES.items():
        names = [source.shown for source, (_, answer) in done if code in answer.notes]
        if names:
            ui.say("info", f"{names[0] if len(names) == 1 else f'{len(names)} images'}: {text}")


def _info(request, images, others, skipped, ctx):
    done = _each(images, skipped, lambda source, tick: child.run(source, None, request, ctx.call, tick=tick))
    _report(done, skipped, others, "no image could be read")
    rows = [[source.shown, answer.format, f"{answer.width} x {answer.height}", amount(answer.size),
             "yes" if answer.location else "no", "yes" if answer.hidden else "no"] for source, answer in done]
    ui.table("picture", "images", ["name", "format", "pixels", "size", "location", "hidden data"], rows)
    return {"count": len(done)}


def _save(request, plan, images, others, skipped, ctx, results):
    def save(source, tick):
        part, fd = results.part()
        try:
            answer = child.run(source, fd, request, ctx.call, tick=tick)
        except NotDone:
            results.drop(part)
            raise
        finally:
            os.close(fd)
        stem = plan.name or source.stem + plan.suffix
        path = results.publish(part, source.folder if plan.folder else "", stem, plan.extension or EXTENSIONS[answer.format])
        return path, answer

    total = _total(images, skipped)
    if plan.folder:
        results.folder(plan.folder)
        if request.action == "strip":  # an extension in -o is then part of the folder's name, not a format
            request = dataclasses.replace(request, to=None)
    done = _each(images, skipped, save)
    _report(done, skipped, others, "no image was written")
    _notes(done)
    before, after = sum(source.size for source, _ in done), sum(answer.size for _, (_, answer) in done)
    paths = [path for _, (path, _) in done]
    if total == 1:
        [(_, (path, answer))] = done
        ui.say("info", f"saved {sources.safe(os.path.relpath(path, ctx.cwd))}: {answer.width} x {answer.height}, "
                       f"{amount(before)} before, {amount(after)} after")
    else:
        place = f" to {sources.safe(os.path.basename(results.top))}" if plan.folder else ""
        ui.say("info", f"wrote {len(done)} of {total} images{place}: {amount(before)} before, {amount(after)} after")
    outputs = {"files": paths, "file": paths[0], "count": len(paths)}
    return outputs | ({"folder": results.top} if plan.folder else {})


def work(request, most, ctx, results):
    """Runs in a thread. Returns the outputs. Raises Failure (told to the user) or Cancelled."""

    def check():
        if ctx.call.cancelled():
            raise Cancelled()

    images, folder_name, others, skipped = sources.find(request.names, ctx.in_dir, ctx.work, request.subfolders, most,
                                                        check)
    if request.action == "info":
        return _info(request, images, others, skipped, ctx)
    base = ctx.in_dir or ctx.work
    has_folder = any(os.path.isdir(os.path.join(base, name)) for name in request.names)
    plan = _plan(request, folder_name, has_folder, _total(images, skipped))
    return _save(request, plan, images, others, skipped, ctx, results)


def run(inputs, ctx):
    """The picture command. Everything about the inputs is checked before a file is read."""
    request = parse(inputs)
    most = env.positive_int(FILES_VAR, DEFAULT_MAX_FILES)
    if most > MOST_FILES:
        raise Failure(f"picture: {FILES_VAR} can be at most {MOST_FILES:,}")
    with Results(ctx.cwd, ctx.call) as results:  # a failure or a cancel leaves nothing of this run behind
        return cancel.run_worker(work, (request, most, ctx, results), ctx.call, "picture")
