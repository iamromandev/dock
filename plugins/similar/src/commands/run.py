"""The similar command: finds the images, has each one measured, groups the ones that match and writes the page."""

import os
import time

from files import result, sources
from plugkit import cancel, env, files, ui
from plugkit.cancel import Call, Cancelled, Failure
from text import page
from work import match, pool

USAGE = -32602
FILES_VAR = "DOCK_SIMILAR_MAX_FILES"
DEFAULT_MAX_FILES = 2_000
DEFAULT = "normal"  # the setting of match.RULES, chosen by the trial
BAR_EVERY = 0.2  # seconds between two changes of the bar


def _count(number, one, many):
    return f"{number} {one if number == 1 else many}"


class Progress:
    """The bar: how many images are read. It changes at most five times a second, and always for the last image. It
    holds no file name."""

    def __init__(self, total):
        self.total = total
        self.shown_at: float | None = None

    def tell(self, done):
        last = done == self.total
        if last or self.shown_at is None or time.monotonic() - self.shown_at >= BAR_EVERY:
            self.shown_at = time.monotonic()
            ui.bar(100 * done // self.total, message=f"{done} of {self.total} images read", done=last)


class Looking(Call):
    """The Call of the pool. The pool stops it after an error, and after a stop `cancel.run_worker` hears nothing
    more, so it must not be the run's own Call. It is cancelled when the run is."""

    def __init__(self, run):
        super().__init__()
        self.run = run

    def cancelled(self):
        return super().cancelled() or self.run.cancelled()


def _name(skipped):
    for shown, reason in skipped:
        ui.say("warn", f"{shown}: {reason}")


def _count_skipped(skipped):
    """With a page, the messages only count what was left out: the page names it."""
    folders = sum(reason in sources.OF_FOLDERS for _, reason in skipped)
    if images := len(skipped) - folders:
        them = "it" if images == 1 else "them"
        ui.say("warn", f"{_count(images, 'image', 'images')} couldn't be used: the page lists {them}")
    if folders:
        them = "it" if folders == 1 else "them"
        ui.say("warn", f"{_count(folders, 'folder', 'folders')} couldn't be read: the page lists {them}")


def similar(names, subfolders, rule, output, most, ctx, outputs):
    """Runs in a thread. Returns the outputs. Raises Failure (told to the user) or Cancelled."""

    def check():
        if ctx.call.cancelled():
            raise Cancelled()

    images, folder_name, others, skipped = sources.find(names, ctx.in_dir, ctx.work, subfolders, most, check)
    if others:
        ui.say("info", f"{_count(others, 'file of another type', 'files of other types')} not used")
    if len(images) < 2:
        _name(skipped)
        raise Failure(f"similar: at least two images are needed to compare, found {len(images)}")
    progress = Progress(len(images))
    progress.tell(0)
    photos, unusable = pool.look_at(images, Looking(ctx.call), progress.tell)
    skipped += unusable
    if len(photos) < 2:
        _name(skipped)
        raise Failure("similar: fewer than two images can be compared: at least two are needed")
    found = match.groups(photos, match.RULES[rule], check)
    if not found:
        _name(skipped)
        ui.say("info", f"no similar photos among {len(photos)} images")
        return {"groups": 0, "extras": 0}
    title = f"Similar photos in {folder_name}" if folder_name else "Similar photos"
    made = page.page(title, len(photos), found, skipped)
    path = result.save(outputs, ctx.cwd, result.stem(output, folder_name), made, ctx.call)
    check()
    _count_skipped(skipped)
    extras = [photo for group in found for photo in group[1:]]
    ui.say("info", f"{_count(len(found), 'group', 'groups')}, {_count(len(extras), 'photo', 'photos')} besides the "
                   f"suggested {'one' if len(found) == 1 else 'ones'} ({page.size(sum(p.size for p in extras))}): "
                   f"saved {sources.safe(os.path.basename(path))}")
    return {"file": path, "groups": len(found), "extras": len(extras)}


def run(inputs, ctx):
    """The similar command. Everything about the inputs is checked before a file is read."""
    names, output = inputs.get("files") or [], inputs.get("output")
    subfolders, rule = inputs.get("subfolders") or False, inputs.get("match") or DEFAULT
    if not (isinstance(names, list) and all(isinstance(name, str) and name for name in names)):
        raise Failure("similar: files must be a list of names", USAGE)
    if not isinstance(output, str | None):
        raise Failure("similar: output must be a string", USAGE)
    if not isinstance(subfolders, bool):
        raise Failure("similar: subfolders is true or false", USAGE)
    if not (isinstance(rule, str) and rule in match.RULES):
        raise Failure("similar: --match is strict, normal or loose", USAGE)
    if not names:
        raise Failure("similar: name the images or folders to compare: similar <image or folder>...", USAGE)
    if output:
        files.plain_name(output, "output")
    most = env.positive_int(FILES_VAR, DEFAULT_MAX_FILES)
    with files.Outputs() as outputs:  # a failure or a cancel leaves no file of this run behind
        return cancel.run_worker(similar, (names, subfolders, rule, output, most, ctx, outputs), ctx.call, "similar")
