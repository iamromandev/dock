"""Interrupted recordings, which the helper keeps for 7 days: record recover saves them, record discard deletes them."""

from clients import client
from clients.client import Kept, Watch
from files import save
from plugkit import cancel, rpc, ui
from plugkit.cancel import Failure
from text import times
from text.clean import clean

LIST_TIMEOUT = 5  # seconds for the read after a change: the work is done, so it must not hold the run for long
NOTHING = "No interrupted recording is kept."
BUSY = "One recording still runs or is being saved. If its command is gone, try again in 10 seconds."


def _found(ctx: rpc.Context) -> list[Kept]:
    """What is kept. The user is told when that is nothing, or not all there is."""
    found, busy = client.kept(ctx)
    if busy or not found:
        ui.say("info", BUSY if busy else NOTHING)
    return found


def show(ctx: rpc.Context) -> dict:
    """Lists what is kept, and neither saves nor deletes any of it."""
    found = _found(ctx)
    if found:
        ui.notify("output", text=_listed(found))
    _rows(found)
    return {"kept": len(found)}


def recover(ctx: rpc.Context) -> dict:
    """Saves every kept recording. One that fails stays kept and does not stop the others."""
    found = _found(ctx)
    if not found:
        _rows(found)
        return {"files": []}
    save.check(ctx.cwd, None, 0)
    files: list[str] = []
    still = 0  # not saved, but kept
    for one in found:
        try:
            done = client.pack(ctx, one.recording)
            path = save.copy(ctx, done.file, f"recording-{one.recording}{save.ENDING}", done.bytes)
            ui.say("info", f"Saved {path.rpartition('/')[2]} ({times.length(done.seconds)}).")
            files.append(path)
        except cancel.Cancelled:
            ui.say("warn", f"Stopped after {len(files)} of {len(found)}: what was not saved is still kept.")
            raise
        except (client.Unknown, save.Missing) as e:
            ui.say("warn", f"The recording of {clean(one.started)} was not saved: {e}")
            continue
        except Failure as e:
            if isinstance(e, client.Refused) and not one.seconds:  # of a helper that was killed right after the start
                ui.say("warn", f"The recording of {clean(one.started)} holds no sound that can be read: `dock record "
                               "discard` deletes it.")
                continue
            still += 1
            ui.say("warn", f"The recording of {clean(one.started)} was not saved and is still kept: {e}")
            continue
        if done.whole:
            forget_saved(one.recording, ctx)
        else:
            ui.say("warn", "The saved file holds less than was recorded, so the original stays kept for the rest of its "
                           "7 days. `dock record recover` would save the same again; `dock record discard` deletes it.")
    _list_again(ctx)
    if len(files) < len(found):
        raise Failure(f"{len(found) - len(files)} of {len(found)} recordings could not be saved" + (
            ": run `dock record recover` again for what is still kept, or `dock record discard` to delete it"
            if still else ""))
    return {"files": files}


def discard(ctx: rpc.Context) -> dict:
    """Deletes every kept recording after a yes."""
    found = _found(ctx)
    if not found:
        _rows(found)
        return {"deleted": 0}
    ui.notify("output", text=_listed(found))
    count = f"{len(found)} recording{'' if len(found) == 1 else 's'}"
    answer = ctx.ask("prompt_user", {"prompt": f"Delete {count} for good? [y/N] ", "kind": "confirm"})
    if answer.get("eof"):
        raise Failure("this needs an answer, and the input has ended: nothing was deleted")
    if str(answer.get("text")).strip().lower() not in ("y", "yes"):
        ui.say("info", "Nothing was deleted.")
        _rows(found)
        return {"deleted": 0}
    failed = 0
    for one in found:
        try:
            client.forget(ctx, one.recording)
        except Failure as e:
            failed += 1
            ui.say("warn", f"The recording of {clean(one.started)} was not deleted: {e}")
    if not failed:
        ui.say("info", f"Deleted {count}.")
    _list_again(ctx)
    if failed:
        raise Failure(f"{failed} of {len(found)} recordings could not be deleted")
    return {"deleted": len(found)}


def _listed(found: list[Kept]) -> str:
    return "".join(f"{clean(k.started)}  {times.length(k.seconds)}\n" for k in found)


def _rows(found: list[Kept]):
    ui.rows("kept", ["Started", "Length"], [[clean(k.started), times.length(k.seconds)] for k in found])


def _list_again(ctx: rpc.Context):
    """The rows after a save or a delete. That is done, so a list that cannot be read, also because of a cancel, is
    left out."""
    try:
        found, _ = client.kept(ctx, LIST_TIMEOUT)
    except (Failure, cancel.Cancelled, KeyError, TypeError, ValueError):
        return
    _rows(found)


def forget_saved(recording: str, ctx: rpc.Context, watch: Watch | None = None):
    """Deletes the helper's copy of a saved recording. The file is there, so a failure here does not fail the run. With
    the `watch` of a recording of this run, `discard` finds a copy that is left at once."""
    try:
        client.forget(ctx, recording)
    except (Failure, cancel.Cancelled) as e:
        if watch:
            watch.close()
            try:
                client.leave(ctx, recording)
            except client.Unknown:  # it is gone after all, or the helper was started again and finds what is left
                pass
        ui.say("warn", "The file is saved, but the helper may still keep a copy: `dock record discard` deletes it.")
        if isinstance(e, cancel.Cancelled):
            raise
