"""mac clean: shows the list, lets the user choose, and removes that after a yes. There is no way around the questions:
an answer that is missing or not understood removes nothing."""

from clients import client
from clients.client import Found, Item, Outcome
from plugkit import cancel, rpc, ui
from plugkit.cancel import Failure
from text import select, units, view

from . import scan

TRIES = 3  # answers to the question which items
WORD = "delete"  # what the user types before something is deleted for good


def run(categories: list[str], permanent: bool, ctx: rpc.Context) -> dict:
    found = client.scan(ctx, categories)
    scan.show(found)
    return offer(found, permanent, ctx)


def offer(found: Found, permanent: bool, ctx: rpc.Context) -> dict:
    """Lets the user choose from the list that was just shown, and removes that after a yes."""
    chosen = _choose(found, ctx)
    done: list[Outcome] = []
    problem = None
    if chosen and _confirmed(chosen, permanent, ctx):
        done, problem = _remove(chosen, "delete" if permanent else "trash", ctx)
        ui.notify("output", text="\n" + view.result(done))
    elif found.items:
        ui.notify("output", text="Nothing was removed.\n")
    count = {kind: sum(o.result == kind for o in done) for kind in ("moved", "deleted", "skipped", "failed")}
    if problem:
        raise problem
    if count["failed"]:
        raise Failure(f"{units.items(count['failed'])} could not be removed")
    return {**scan.outputs(found), **count, "bytes_removed": sum(o.freed for o in done)}


def _answer(prompt: str, ctx: rpc.Context) -> str:
    """The line the user types. When the input has ended there is nobody to say yes, and the run fails."""
    text = ctx.ask("prompt_user", {"prompt": prompt}).get("text")
    if not isinstance(text, str):
        raise Failure("this needs an answer and got none: nothing was removed")
    return text.strip()


def _choose(found: Found, ctx: rpc.Context) -> list[Item]:
    blocked = {n for n, i in enumerate(found.items, 1) if i.state == "in use"}
    if len(blocked) == len(found.items):  # also when nothing was found
        return []
    default = [n for n, i in enumerate(found.items, 1) if i.state == "selected"]
    enter = f"the selected ones ({','.join(map(str, default))})" if default else "none"
    for _ in range(TRIES):
        text = _answer(f"Which ones? Numbers such as 1,3-5, or all, or none. Enter takes {enter}: ", ctx)
        try:
            numbers = select.parse(text, len(found.items), blocked)
        except select.Wrong as e:
            ui.say("warn", str(e))
            continue
        return [found.items[n - 1] for n in (default if numbers is None else numbers)]
    raise Failure(f"no usable answer after {TRIES} tries: nothing was removed")


def _confirmed(chosen: list[Item], permanent: bool, ctx: rpc.Context) -> bool:
    what = f"{units.items(len(chosen))} ({units.size(view.total(chosen))})"
    question = f"Delete {what} for good, without the Trash?" if permanent else f"Move {what} to the Trash?"
    if _answer(f"{question} [y/N] ", ctx).lower() not in ("y", "yes"):
        return False
    if not permanent:
        return True
    ui.notify("output", text=view.last_look(chosen))
    return _answer(f"This cannot be undone. Type {WORD} to go on: ", ctx) == WORD


def _remove(chosen: list[Item], mode: str, ctx: rpc.Context) -> tuple[list[Outcome], Failure | None]:
    """Removes the items one by one. The second value is why it stopped before the last one, if it did."""
    done: list[Outcome] = []
    try:
        for n, item in enumerate(chosen):
            cancel.stop_if_cancelled()
            ui.bar(100 * n / len(chosen), message=f"removing {n + 1} of {len(chosen)}: {view.label(item)}")
            try:
                done.append(client.remove(ctx, item, mode))
            except client.Stale:
                # The other ids are from the same scan, so they have ended too.
                problem = Failure("the list is out of date: it works for 10 minutes, or until the helper restarts. "
                                  "To go on, run the command again")
                return done + [Outcome(i, "skipped", "the list is out of date", 0) for i in chosen[n:]], problem
            except client.Down:
                return done + [Outcome(i, "skipped", "the helper is not running", 0) for i in chosen[n:]], client.Down(
                    stopped=True)
            except Failure as e:  # no clear answer, for example because the helper was stopped meanwhile
                done.append(Outcome(item, "failed", f"{e}; look whether it is still there", 0))
    except cancel.Cancelled:
        _show_stopped(done, chosen, mode)
        raise
    ui.bar(100, message="done", done=True)
    return done, None


def _show_stopped(done: list[Outcome], chosen: list[Item], mode: str):
    """What a cancel leaves behind. The helper leaves the current item alone if it had not started on it, else it
    finishes it; nobody is told which."""
    text = "\n" + (view.result(done) if done else "")
    if len(done) < len(chosen):
        ending = "go to the Trash" if mode == "trash" else "be deleted"
        text += f"Stopped. {view.label(chosen[len(done)])} may still {ending}; nothing after it was touched.\n"
    ui.notify("output", text=text)
