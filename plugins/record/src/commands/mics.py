"""record mics: lists the microphones. Also the choice of one for a recording. Neither switches any of them on."""

from clients import client
from clients.client import Mic
from plugkit import rpc, ui
from plugkit.cancel import Failure
from text.clean import clean


def run(ctx: rpc.Context) -> dict:
    found = client.mics(ctx)
    lines = [f"{clean(m.name)}{' (default)' if m.default else ''}" for m in found]
    ui.notify("output", text="".join(f"{line}\n" for line in lines) or "No microphone was found.\n")
    return {"mics": [clean(m.name) for m in found]}


def choose(found: list[Mic], text: str | None) -> Mic:
    """The one microphone whose name is the text or else has it, or the Mac's default without a text."""
    if not found:
        raise Failure("no microphone was found: connect one, then run the command again")
    if text is None:
        fits = [m for m in found if m.default]
        problem = "macOS names no default microphone: choose one with --mic"
    else:
        fits = [m for m in found if text.casefold() == m.name.casefold()] or [
            m for m in found if text.casefold() in m.name.casefold()]
        shown = repr(clean(text, 40))
        problem = f"more than one microphone has {shown} in its name" if fits else f"no microphone has {shown} in its name"
    if len(fits) != 1:
        raise Failure(f"{problem}. {'These do' if fits else 'There are'}: "
                      f"{', '.join(clean(m.name) for m in fits or found)}")
    return fits[0]
