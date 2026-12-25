"""The describe command: finds the images, has the model describe each one and writes one Markdown file."""

import os
import time

from files import memory, result, sources
from plugkit import cancel, env, files, ui
from plugkit.cancel import Cancelled, Failure
from text import prompt
from text.entry import markdown
from work import ask, child
from work.child import NotDone

USAGE = -32602
FILES_VAR = "DOCK_DESCRIBE_MAX_FILES"
DEFAULT_MAX_FILES = 2_000
BAR_EVERY = 0.2  # seconds between two changes of the bar
ESTIMATE_FROM = 2  # images done before the time left is shown


def _count(number, one, many):
    return f"{number} {one if number == 1 else many}"


def _state(fd):
    status = os.fstat(fd)
    return status.st_size, status.st_mtime_ns


def left(seconds):
    """The time left in words. It is an estimate, so whole minutes will do."""
    minutes = round(seconds / 60)
    if minutes < 1:
        return "less than a minute left"
    hours, rest = divmod(minutes, 60)
    return f"about {f'{hours} h ' if hours else ''}{rest} min left"


class Progress:
    """The bar. A change that comes too soon after the last one is held back until a later `tick`, or `show`."""

    def __init__(self, total):
        self.total = total
        self.held: tuple[int, str] | None = None  # images done, the one in work
        self.shown_at: float | None = None
        self.model_time, self.model_images = 0.0, 0

    def now(self, number, shown):
        self.held = number, shown
        self.tick()

    def asked(self, seconds):
        """The model was busy that long with one image."""
        self.model_time += seconds
        self.model_images += 1

    def tick(self):
        if self.shown_at is None or time.monotonic() - self.shown_at >= BAR_EVERY:
            self.show()

    def show(self):
        if self.held is None:
            return
        number, shown = self.held
        message = f"{number} of {self.total} done, now {shown}"
        if number >= ESTIMATE_FROM and self.model_images:
            message += f", {left(self.model_time / self.model_images * (self.total - number))}"
        ui.bar(100 * number // self.total, message=message)
        self.held, self.shown_at = None, time.monotonic()


class Describer:
    """Gets the entry of one image after the other: from memory, or from the model."""

    def __init__(self, model, ctx, progress, check):
        self.model, self.call, self.progress, self.check = model, ctx.call, progress, check
        self.memory = memory.Memory(ctx.data_dir)
        self.known = {}  # of this run, for the same image twice; also when nothing can be remembered
        self.remembered = set()  # the keys that came from an earlier run
        self.from_memory = 0  # images
        self.told = set()
        self.tell()

    def tell(self):
        """Says once what is wrong with the memory."""
        for wrong, text in ((self.memory.damaged, "some remembered descriptions are damaged: those images are described again"),
                            (self.memory.failed, "descriptions can't be remembered: a stopped run would start over")):
            if wrong and text not in self.told:
                self.told.add(text)
                ui.say("warn", text)

    def _ask(self, jpeg, key):
        self.progress.show()  # nothing moves the bar while the model is at work
        started = time.monotonic()
        try:
            return self.model.ask(jpeg, self.memory.has_failed(key))
        except (NotDone, ask.Stuck):
            self.memory.put_failed(key)
            raise
        finally:
            self.progress.asked(time.monotonic() - started)

    def _new(self, fd, size, key, before):
        """The model's Entry. It is filed under `key` only if the file is still the one that was hashed."""
        jpeg = child.shrink(fd, size, self.call, tick=self.progress.tick)
        same = _state(fd) == before
        entry = self._ask(jpeg, key)
        if same:
            self.known[key] = entry
            self.memory.put(key, entry)  # at once: the next image may be the one the run is stopped at
        return entry

    def _kept(self, key):
        """The Entry of this run or of an earlier one, or None."""
        entry = self.known.get(key)
        if entry is None and (entry := self.memory.get(key)):
            self.known[key] = entry
            self.remembered.add(key)
        self.from_memory += key in self.remembered
        return entry

    def one(self, source):
        """The Entry of the image. The descriptor that is hashed is the one the child reads. Raises NotDone, Unusable
        or Cancelled."""
        fd, size = child.open_image(source.path)
        try:
            before = _state(fd)
            try:
                key = memory.key(memory.digest(fd, self.check), self.model.name)
            except OSError:
                raise NotDone(child.UNREADABLE) from None
            entry = self._kept(key)
            if entry is None:
                return self._new(fd, size, key, before)
            self.model.failures = 0
            return entry
        finally:
            os.close(fd)
            self.tell()


def _name(skipped):
    for shown, reason in skipped:
        ui.say("warn", f"{shown}: {reason}")


def _each(images, skipped, describer, progress):
    """[(source, its Entry)], with progress. The ones that are not described go to `skipped`."""
    done = []
    for number, source in enumerate(images):
        progress.now(number, source.shown)
        try:
            done.append((source, describer.one(source)))
        except NotDone as e:
            skipped.append((source.shown, sources.safe(str(e))))
        except ask.Unusable as e:
            if isinstance(e, ask.Stuck):
                skipped.append((source.shown, sources.safe(e.reason)))
            _name(skipped)
            kept = ""
            if done and not describer.memory.failed:
                kept = (f"; {len(done)} of {_count(len(images), 'image', 'images')} are described and remembered, "
                        "so the same command goes on from there")
            raise Failure(f"describe: {sources.safe(str(e))}{kept}") from None
    if images:
        ui.bar(100, message=f"{len(images)} of {len(images)} done", done=True)
    return done


def _report(done, skipped, others):
    """Names what was not described. Raises Failure when that is everything."""
    if not done and len(skipped) == 1:
        raise Failure(f"describe: {skipped[0][0]}: {skipped[0][1]}")
    _name(skipped)
    if others:
        ui.say("info", f"{_count(others, 'file of another type', 'files of other types')} not used")
    if not done:
        raise Failure(f"describe: {'no image was described' if skipped else 'no images found'}")


def describe(names, subfolders, model, output, most, ctx, outputs):
    """Runs in a thread. Returns the outputs. Raises Failure (told to the user) or Cancelled."""

    def check():
        if ctx.call.cancelled():
            raise Cancelled()

    images, folder_name, others, skipped = sources.find(names, ctx.in_dir, ctx.work, subfolders, most, check)
    # a folder that was left out is no image
    stems = [source.stem for source in images] + [shown for shown, why in skipped if why not in sources.OF_FOLDERS]
    progress = Progress(len(images))
    describer = Describer(ask.Model(ctx, model), ctx, progress, check)
    done = _each(images, skipped, describer, progress)
    _report(done, skipped, others)
    path = result.save(outputs, ctx.cwd, result.stem(output, folder_name, stems), done, ctx.call)
    check()
    if len(stems) == 1:
        [(source, entry)] = done
        ui.notify("output", text=markdown(source.shown, entry))
    remembered = f", {describer.from_memory} of {len(done)} from memory" if describer.from_memory else ""
    ui.say("info", f"described {len(done)} of {_count(len(stems), 'image', 'images')}{remembered}: "
                   f"saved {sources.safe(os.path.basename(path))}")
    return {"file": path, "count": len(done)}


def _forget(ctx):
    kept = memory.Memory(ctx.data_dir)
    removed = kept.forget()
    if kept.failed and ctx.data_dir is not None:
        raise Failure(f"describe: not everything remembered could be removed ({removed} removed)")
    ui.say("info", f"removed {_count(removed, 'remembered description', 'remembered descriptions')}")
    return {"count": removed}


def run(inputs, ctx):
    """The describe command. Everything about the inputs is checked before a file is read."""
    names, model, output = inputs.get("files") or [], inputs.get("model"), inputs.get("output")
    subfolders, forget = inputs.get("subfolders") or False, inputs.get("forget") or False
    if not (isinstance(names, list) and all(isinstance(name, str) and name for name in names)):
        raise Failure("describe: files must be a list of names", USAGE)
    if not (isinstance(model, str | None) and isinstance(output, str | None)):
        raise Failure("describe: model and output must be strings", USAGE)
    if not (isinstance(subfolders, bool) and isinstance(forget, bool)):
        raise Failure("describe: subfolders and forget are true or false", USAGE)
    if forget:
        if names or model or output or subfolders:
            raise Failure("describe: --forget stands alone: describe --forget", USAGE)
        return _forget(ctx)
    if not names:
        raise Failure("describe: name at least one image or folder: describe <file or folder>...", USAGE)
    if output:
        files.plain_name(output, "output")
    most = env.positive_int(FILES_VAR, DEFAULT_MAX_FILES)
    with files.Outputs() as outputs:  # a failure or a cancel leaves no file of this run behind
        return cancel.run_worker(describe, (names, subfolders, model or prompt.MODEL, output, most, ctx, outputs),
                                 ctx.call, "describe")
