"""mac clean: shows the list, lets the user choose, and removes that after a yes. There is no way around the questions:
an answer that is missing or not understood removes nothing."""

from clients import client
from clients.client import Found, Item, Outcome
from plugkit import cancel, rpc, ui
from plugkit.cancel import Failure
from text import units, view

from . import scan

ROWS = 1_000  # the most a host takes in one list
UNKNOWN = -32601  # what a host answers to a question it does not know
WORD = "delete"  # what the user types before something is deleted for good


def run(categories: list[str], permanent: bool, ctx: rpc.Context) -> dict:
    return offer(client.scan(ctx, categories), permanent, ctx)


def offer(found: Found, permanent: bool, ctx: rpc.Context, nothing: str = scan.NOTHING) -> dict:
    """Lets the user choose from what was found, and removes that after a yes. The host shows the list, so only what
    is not in it is printed. `nothing` is what to say when no item was found."""
    scan.show(found, nothing, view.notes)
    if len(found.items) > ROWS:
        ui.notify("output", text=view.left_out(len(found.items) - ROWS))
    chosen = _choose(found.items[:ROWS], ctx) if found.items else []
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


def _ask(method: str, params: dict, ctx: rpc.Context) -> dict:
    """The user's answer. When the input has ended there is nobody to say yes, and the run fails."""
    try:
        answer = ctx.ask(method, params)
    except rpc.HostError as e:
        if method == "pick" and e.host_code == UNKNOWN:
            raise Failure("this dock is too old to ask which items to remove: update dock, then run the command "
                          "again. Nothing was removed") from None
        raise Failure(f"{e}: nothing was removed") from None
    if answer.get("eof"):
        raise Failure("this needs an answer and got none: nothing was removed")
    return answer


def _answer(prompt: str, ctx: rpc.Context, **params: str) -> str:
    """The line the user types."""
    text = _ask("prompt_user", {"prompt": prompt, **params}, ctx).get("text")
    if not isinstance(text, str):
        raise Failure("this needs an answer and got none: nothing was removed")
    return text.strip()


def _choose(found: list[Item], ctx: rpc.Context) -> list[Item]:
    """The items the user chose. The host checks the answer too, but one wrong key here could remove the wrong item."""
    rows = view.rows(found)
    keys = _ask("pick", {"title": "What to clean", "columns": ["name", "path"], "rows": rows}, ctx).get("keys")
    free = {row["key"]: item for row, item in zip(rows, found, strict=True) if "blocked" not in row}
    if not isinstance(keys, list) or not all(isinstance(k, str) and k in free for k in keys) or (
            len(set(keys)) < len(keys)):
        raise Failure("dock sent an answer that does not fit the list: nothing was removed")
    return [item for key, item in free.items() if key in keys]


def _confirmed(chosen: list[Item], permanent: bool, ctx: rpc.Context) -> bool:
    what = f"{units.items(len(chosen))} ({units.size(view.total(chosen))})"
    question = f"Delete {what} for good, without the Trash?" if permanent else f"Move {what} to the Trash?"
    if _answer(f"{question} [y/N] ", ctx, kind="confirm").lower() not in ("y", "yes"):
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
    finishes it; nobody is told which. The total comes last, as after a run that was not stopped."""
    text = "\n"
    if len(done) < len(chosen):
        ending = "go to the Trash" if mode == "trash" else "be deleted"
        text += f"Stopped. {view.label(chosen[len(done)])} may still {ending}; nothing after it was touched.\n"
    ui.notify("output", text=text + (view.result(done) if done else ""))
