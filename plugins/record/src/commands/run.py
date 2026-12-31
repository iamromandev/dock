"""The record command: checks the inputs before anything is asked of the helper, then runs the action."""

from files import save
from plugkit import rpc
from plugkit.cancel import Failure

from . import kept, mics, record

ACTIONS = {"mics": mics.run, "recover": kept.recover, "discard": kept.discard, "kept": kept.show}
MOST = 240  # minutes; also the limit without --minutes, since transcribe takes at most 4 hours


def _refuse(message: str) -> Failure:
    return Failure(message, -32602)


def run(inputs: dict, ctx: rpc.Context) -> dict:
    action, minutes = rpc.optional_str(inputs, "action"), inputs.get("minutes")
    mic, output = rpc.optional_str(inputs, "mic"), rpc.optional_str(inputs, "output")
    device = rpc.optional_str(inputs, "device")
    if action is not None:
        if action not in ACTIONS:
            raise _refuse(f"unknown action {action[:40]!r}: use none to record, or one of {', '.join(ACTIONS)}")
        for flag, given in (("--minutes", minutes), ("--mic", mic), ("--output", output), ("--device", device)):
            if given is not None:
                raise _refuse(f"{flag} only goes with a recording, not with {action}")
        return ACTIONS[action](ctx)
    if minutes is not None and (not isinstance(minutes, int) or isinstance(minutes, bool) or not 1 <= minutes <= MOST):
        raise _refuse(f"--minutes must be a whole number from 1 to {MOST}")
    if mic is not None and not mic.strip():
        raise _refuse("--mic needs a part of the microphone's name")
    if device is not None and (mic is not None or not device.strip()):
        raise _refuse("--device needs a microphone's id, and it does not go with --mic")
    if output is not None:
        save.check_name(output)
    return record.run((minutes or MOST) * 60, minutes is not None, mic, output, ctx, device)
