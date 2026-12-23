"""The client of the helper on the host. It names things to remove only by the ids of a scan, never by path."""

import json
import os
import re
import urllib.parse
from dataclasses import dataclass
from pathlib import Path

from plugkit import cancel, net, rpc, ui
from plugkit.cancel import Failure
from text import units

URL_VAR = "DOCK_MAC_URL"  # for the tests only: the manifest does not pass it on, so no setting can redirect the token
DEFAULT_URL = "http://host.docker.internal:7870"
START = "dock plugin install"
POLL = 0.3  # seconds between two questions about a running scan; the helper stops it after 4 s without one
RETRY = 1.0  # seconds before asking again while the helper removes something else
TIMEOUT = 30  # seconds for an answer that needs no work
REMOVE_TIMEOUT = 3600  # the helper answers only when the item is gone, which takes minutes for a large folder
MAX_REPLY = 8_000_000  # bytes accepted in one answer


class Down(Failure):
    """The helper cannot be reached. `stopped`: it could be before, in this run."""

    def __init__(self, stopped: bool = False):
        approve = f"run `{START}` for this plugin again and answer the question about host:server with yes"
        super().__init__("the mac helper stopped: run the command again, which starts the helper. Only if that fails, "
                         f"{approve}" if stopped else
                         f"the mac helper is not running. dock starts it once you approved it: {approve}")


class Stale(Failure):
    """An id that does not work any more."""


@dataclass(frozen=True)
class Item:
    """One thing the helper can remove."""

    id: str
    category: str
    name: str
    path: str
    size: int
    state: str  # "selected", "not selected" or "in use"
    reason: str | None  # why it is in use, or what else to know about it

    @property
    def linked(self) -> bool:
        """Whether the file has other names. Removing this one frees no space while they exist. Only the reason tells."""
        return "hard links" in (self.reason or "")


@dataclass(frozen=True)
class Found:
    items: list[Item]  # largest first
    skipped: list[dict]  # {"path", "reason"} of what could not be looked at
    more: int = 0  # large files that matched besides the items


@dataclass(frozen=True)
class Outcome:
    """What became of an item: "moved", "deleted", "skipped" or "failed", with the reason for the last two."""

    item: Item
    result: str
    reason: str | None
    bytes: int

    @property
    def freed(self) -> int:
        return 0 if self.item.linked else self.bytes


def scan(ctx: rpc.Context, categories: list[str]) -> Found:
    """What the helper finds in these categories. Shows a progress bar."""
    return cancel.run_worker(_scan, (ctx, {"categories": categories}), ctx.call, "mac")


def find_large(ctx: rpc.Context, folders: list[str], min_mb: int, days: int) -> Found:
    """The files in these folders (full paths) that are large, or old. Shows a progress bar."""
    wanted = {"large": {"folders": folders, "min_mb": min_mb, "days": days}}
    return cancel.run_worker(_scan, (ctx, wanted), ctx.call, "mac")


def remove(ctx: rpc.Context, item: Item, mode: str) -> Outcome:
    """Has the helper remove one item; `mode` is trash or delete. Raises Stale when its id has ended."""
    return cancel.run_worker(_remove, (ctx, item, mode), ctx.call, "mac")


def _scan(ctx: rpc.Context, wanted: dict) -> Found:
    ui.bar(None, message="scanning")
    status, reply = _ask(ctx, "/scan", wanted)
    if status == 409:
        raise Failure("the helper is still busy with another scan, perhaps one that was just cancelled: "
                      "wait a few seconds and run the command again")
    scan_id = _checked(status, reply)["scan"]
    while True:
        try:
            reply = _checked(*_ask(ctx, "/scan/poll", {"scan": scan_id}))
        except Down:
            raise Down(stopped=True) from None
        if reply["done"]:
            break
        ui.bar(None, message=f"scanning: {reply['files']:,} files, {units.size(reply['bytes'])}")
        _wait(POLL)
    ui.bar(100, message="scanned", done=True)
    return Found([Item(**i) for i in reply["items"]], reply["skipped"], reply["more"])


def _remove(ctx: rpc.Context, item: Item, mode: str) -> Outcome:
    while True:
        status, reply = _ask(ctx, "/remove", {"item": item.id, "mode": mode}, REMOVE_TIMEOUT)
        if status != 409:
            break
        _wait(RETRY)  # the id still works, until it is too old
    reply = _checked(status, reply)
    return Outcome(item, reply["result"], reply["reason"], reply["bytes"])


def _wait(seconds: float):
    if cancel.cancelled.wait(seconds):
        raise cancel.Cancelled()


def _checked(status: int, reply: dict) -> dict:
    """The answer, when it is one; else raises a Failure with the helper's reason."""
    if status == 200:
        return reply
    reason = str(reply.get("error"))
    if status == 410:
        raise Stale(reason)
    if status == 401:
        raise Failure("the mac helper that runs is not the one of this plugin: run "
                      "`dock server stop dev.dock.mac`, then the command again")
    raise Failure(reason)


def _ask(ctx: rpc.Context, path: str, body: dict, timeout: float = TIMEOUT) -> tuple[int, dict]:
    """One POST; gives the status and the JSON answer."""
    base = os.environ.get(URL_VAR) or DEFAULT_URL
    net.check_url(base, URL_VAR)
    token = _token(ctx)
    _probe(base, ctx.call)
    status, data = net.request(base, path, json.dumps(body).encode(), ctx.call, service="mac", var=URL_VAR,
                               start=START, read_timeout=timeout, max_reply=MAX_REPLY,
                               content_type="application/json", headers={"X-Dock-Token": token})
    try:
        reply = json.loads(data)
    except ValueError:
        reply = None
    if not isinstance(reply, dict):
        raise Failure(f"the mac helper sent an answer that cannot be read (HTTP {status})")
    return status, reply


def _token(ctx: rpc.Context) -> str:
    """The token of the helper that runs now. Read for every request, since each start of the helper makes a new one."""
    if ctx.data_dir is None:
        raise Down()
    try:
        token = (Path(ctx.data_dir) / "token").read_text(encoding="ascii")
    except (OSError, ValueError):
        raise Down() from None
    if not re.fullmatch(r"[0-9a-f]+", token):
        raise Down()
    return token


def _probe(base: str, call: cancel.Call):
    """Raises Down when nothing listens at `base`. plugkit reports that as a plain Failure whose advice (how to start
    a server, which variable to set) does not fit here."""
    parts = urllib.parse.urlsplit(base)
    try:
        cancel.open_socket(parts.hostname, parts.port or 80, call, 10).close()
    except OSError:
        if call.cancelled():
            raise cancel.Cancelled() from None
        raise Down() from None
