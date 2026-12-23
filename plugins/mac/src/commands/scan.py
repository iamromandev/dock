"""mac scan: shows what could be removed, and changes and asks nothing."""

from clients import client
from plugkit import rpc, ui
from text import view


def show(found: client.Found, nothing: str = "Nothing to clean was found."):
    """Shows what a scan found; `nothing` is what to say when that is no item."""
    if found.items or found.skipped:
        ui.notify("output", text=view.found(found))
    if not found.items:
        ui.notify("output", text=f"{nothing}\n")


def outputs(found: client.Found) -> dict:
    return {"items": len(found.items), "bytes": view.total(found.items)}


def run(categories: list[str], ctx: rpc.Context) -> dict:
    found = client.scan(ctx, categories)
    show(found)
    return outputs(found)
