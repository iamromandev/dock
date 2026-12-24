"""mac scan: shows what could be removed, and changes and asks nothing."""

from collections.abc import Callable

from clients import client
from plugkit import rpc, ui
from text import view

NOTHING = "Nothing to clean was found."


def show(found: client.Found, nothing: str = NOTHING, part: Callable[[client.Found], str] = view.found):
    """Shows what a scan found, or the `part` of it that this gives; `nothing` is what to say when that is no item."""
    if text := part(found):
        ui.notify("output", text=text)
    if not found.items:
        ui.notify("output", text=f"{nothing}\n")


def outputs(found: client.Found) -> dict:
    return {"items": len(found.items), "bytes": view.total(found.items)}


def run(categories: list[str], ctx: rpc.Context) -> dict:
    found = client.scan(ctx, categories)
    show(found)
    return outputs(found)
