"""One recording. The microphone goes on only after an answer to the start question. While a question is open dock
handles no other message of a plugin, so a recording has either a question that stops it or a clock."""

from clients import client
from clients.client import Mic, Started, Watch
from files import save
from plugkit import cancel, rpc, ui
from plugkit.cancel import Failure
from text import times
from text.clean import clean

from . import kept, mics

SURE = 3.0  # seconds of sound after which the helper has told silence; a microphone that gives nothing stays at 0
TICK = 0.1  # seconds between two looks at the watch
DRAW = 0.5  # the same while the clock is shown
RECOVER = ("kept on this Mac for 7 days. `dock record recover` saves it to the current folder, `dock record discard` "
           "deletes it.")
CANCEL = "The recording stops and is kept on this Mac for 7 days."
UNKNOWN = f"The microphone goes off within 15 seconds, and what was recorded until then is {RECOVER}"
RESTARTED = f"The record helper was restarted, so the recording ended. What it had until then is {RECOVER}"


def run(seconds: int, timed: bool, mic_text: str | None, output: str | None, ctx: rpc.Context,
        device: str | None = None) -> dict:
    """Records for at most `seconds`, until the user stops it or, when `timed`, with a clock and to the end."""
    save.check(ctx.cwd, output, seconds)
    ready = client.ready(ctx, seconds)
    mic = mics.choose(ready.mics, mic_text, device)
    if count := len(ready.kept):
        ui.say("info", f"{count} interrupted recording{' is' if count == 1 else 's are'} kept, each for 7 days: "
                       "`dock record recover` saves, `dock record discard` deletes.")
    _permission(mic, ctx)
    started = _start(mic, seconds, ctx)
    ui.say("info", f"Recording with {clean(mic.name)} since {_time(started.started)}. "
                   f"It stops by itself at {_time(started.until)} at the latest. Ctrl-Z does not stop it.")
    name = output or f"recording-{started.recording}{save.ENDING}"
    with Watch(ctx, started.recording) as watch:  # until the recording is forgotten or left
        path, done = _record(started, watch, mic, seconds if timed else None, name, ctx)
        _tell(path, name, done, timed)
        if done.whole:
            kept.forget_saved(started.recording, ctx, watch)
        else:
            _keep_original(watch, started, ctx)
    return {"file": path, "seconds": done.seconds}


def _time(text: str) -> str:
    """The time of day in what the helper sent."""
    return clean(text.rpartition(" ")[2], 20)


def _permission(mic: Mic, ctx: rpc.Context):
    """Returns only when somebody at the keyboard said yes."""
    answer = ctx.ask("prompt_user", {
        "prompt": f"Press Enter to start recording with {clean(mic.name)} (any other text stops): ",
        "kind": "button", "label": "Start", "message": f"Record with {clean(mic.name)}?"})
    if answer.get("eof"):
        raise Failure("the input has ended, and recording needs someone at the keyboard to press Enter: nothing was "
                      "recorded")
    if answer.get("text") not in ("", "y"):
        raise Failure("nothing was recorded")


def _start(mic: Mic, seconds: int, ctx: rpc.Context) -> Started:
    try:
        return client.start(ctx, mic, seconds)
    except (client.Refused, client.Down):
        raise
    except Exception:  # without an id there is nothing to leave; the helper ends what nobody watches
        ui.say("warn", f"The helper did not say whether it began to record. {UNKNOWN}")
        raise


def _record(started: Started, watch: Watch, mic: Mic, total: int | None, name: str,
            ctx: rpc.Context) -> tuple[str, client.Done]:
    """From the start to the saved file. Whatever goes wrong, the recording is given up and the user told where the audio
    is."""
    ended = done = None
    try:
        _follow(watch, total)
        if total is None and watch.state.ended is None:
            _wait_for_enter(ctx, mic, started, watch.state.seconds)
        ended = watch.state.ended
        if ended not in ("silent", "interrupted"):
            done = client.stop(ctx, started.recording)
            ended = done.ended
        if ended == "silent":
            raise Failure(_silence(mic))
        if done is None or ended == "interrupted":
            raise Failure("the recording was interrupted, perhaps because the Mac went to sleep")
        return save.copy(ctx, done.file, name, done.bytes), done
    except Exception as error:
        if ended == "silent":  # nothing is kept of it
            raise
        watch.close()  # first: a question for the state would hide the recording from `recover` again
        try:
            still = client.leave(ctx, started.recording)
        except client.Unknown:
            if done is None and isinstance(error, client.Unknown | client.Down):
                raise Failure(RESTARTED) from None
            ui.say("warn", _not_saved(None, done) if done else RESTARTED)
        else:
            ui.say("warn", _not_saved(still, done) if done else _interrupted(still, watch.state.seconds))
        if isinstance(error, client.Down):  # it was there at the start, so the advice to approve it does not fit
            raise client.Down(stopped=True) from None
        raise


def _keep_original(watch: Watch, started: Started, ctx: rpc.Context):
    """What was saved is less than what was recorded, so the helper's copy is not deleted."""
    watch.close()
    try:
        still = client.leave(ctx, started.recording)
    except client.Unknown:
        still = None
    original = {True: "The original is kept on this Mac for 7 days: `dock record discard` deletes it.",
                False: "Nothing more of it is kept.",
                None: "`dock record recover` shows whether the original is still kept."}[still]
    ui.say("warn", f"The saved file holds less than was recorded. {original}")


def _follow(watch: Watch, total: int | None):
    """Waits until the recording has ended or, without a clock (`total`), until it is sure that there is sound."""
    while True:
        state = watch.state
        if total is not None:
            passed = min(state.seconds, total)
            over = state.ended is not None
            left = "" if over else f", {times.clock(total - int(passed))} left"
            ui.bar(100 * passed / total, message=f"{times.clock(passed)} of {times.clock(total)}{left}", done=over)
        if state.ended is not None or (total is None and state.seconds >= SURE):
            return
        if watch.unknown:
            raise client.Unknown("the helper does not know this recording")
        if watch.gone:
            raise client.Down(stopped=True)
        if cancel.cancelled.wait(TICK if total is None else DRAW):
            raise cancel.Cancelled()


def _wait_for_enter(ctx: rpc.Context, mic: Mic, started: Started, passed: float):
    """While this question is open no other message of the plugin is handled, so an app counts on from `passed`."""
    question = {
        "prompt": "Press Enter to stop: ", "kind": "button", "label": "Stop", "elapsed": passed,
        "message": f"Recording with {clean(mic.name)}. It stops by itself at {_time(started.until)} at the latest.",
        "cancel": CANCEL}
    if ctx.ask("prompt_user", question).get("eof"):
        raise Failure("the input ended while recording")


def _tell(path: str, name: str, done: client.Done, timed: bool):
    saved = path.rpartition("/")[2]
    if saved != name:
        ui.say("warn", f"{name} was taken meanwhile, so the recording has another name.")
    if done.ended == "lost":
        ui.say("warn", "The recording stopped early: the microphone was disconnected or the recorder failed. "
                       f"It has only the first {times.length(done.seconds)}.")
    elif done.ended == "limit" and not timed:
        ui.say("info", "The recording stopped by itself at the limit of 4 hours.")
    ui.say("info", f"Saved {saved} ({times.length(done.seconds)}).")


def _interrupted(kept: bool | None, seconds: float) -> str:
    if kept is None:
        return f"The recording was interrupted, and the helper did not answer. {UNKNOWN}"
    after = f"The recording was interrupted after {times.length(seconds)}"
    return f"{after}. Its audio is {RECOVER}" if kept else f"{after}, and nothing of it was kept."


def _not_saved(kept: bool | None, done: client.Done) -> str:
    text = f"The recording ({times.length(done.seconds)}) was not saved"
    if kept is None:
        return f"{text}. `dock record recover` shows whether its audio is still kept."
    return f"{text}. Its audio is {RECOVER}" if kept else f"{text}, and nothing of it is kept."


def _silence(mic: Mic) -> str:
    return (f"nothing was recorded: {clean(mic.name)} gave no sound at all. There are two possible causes. "
            "(1) macOS gives no permission: in System Settings > Privacy & Security > Microphone, allow the app that "
            f"started dock (such as Terminal), then run `{client.RESTART}`, because the helper gets a new permission "
            "only when it starts again. (2) The microphone is muted, or it is the wrong one: `dock record mics` lists "
            "them, and --mic chooses one")
