"""The client of the helper on the host, which does the recording. It names a recording and a microphone only by the ids
the helper gave, never by path."""

import http.client
import json
import os
import re
import threading
import time
import urllib.parse
from dataclasses import dataclass
from pathlib import Path

from plugkit import cancel, net, rpc
from plugkit.cancel import Failure
from text.clean import clean

URL_VAR = "DOCK_RECORD_URL"  # for the tests only: the manifest does not pass it on, so no setting can redirect the token
DEFAULT_URL = "http://host.docker.internal:7871"
START = "dock plugin install"
RESTART = "dock server stop dev.dock.record"
EVERY = 1.0  # seconds between two questions of the watch; the helper ends the recording after 10 s without one
GONE = 10.0  # seconds without an answer after which the helper counts as gone
WATCH = 2.0  # seconds for one answer to the watch, so that one lost request leaves time for the next
LEAVE = 2.0  # seconds for the last word after a cancel: dock kills the plugin after 5
TIMEOUT = 30  # seconds for an answer that needs little work
PACK_TIMEOUT = 300  # the helper answers only when the file is repacked
MAX_REPLY = 1_000_000  # bytes accepted in one answer
ID = r"\d{8}-\d{6}(-\d+)?"


class Down(Failure):
    """The helper cannot be reached. `stopped`: it could be before, in this run."""

    def __init__(self, stopped: bool = False):
        approve = f"run `{START}` for this plugin again and answer the question about host:server with yes"
        super().__init__("the record helper stopped answering: the next `dock record` command starts it again" if stopped
                         else f"the record helper is not running. dock starts it once you approved it: {approve}")


class Refused(Failure):
    """The helper answered with an error, so it did nothing."""


class Unknown(Refused):
    """An id that does not work any more."""


@dataclass(frozen=True)
class Mic:
    id: str
    name: str  # as macOS gives it: clean it before showing it
    default: bool


@dataclass(frozen=True)
class Kept:
    """An interrupted recording."""

    recording: str
    started: str  # local time; this container's clock is UTC
    seconds: float


@dataclass(frozen=True)
class Ready:
    mics: list[Mic]
    kept: list[Kept]  # oldest first


@dataclass(frozen=True)
class Started:
    recording: str
    started: str
    until: str


@dataclass(frozen=True)
class State:
    seconds: float
    ended: str | None  # why it is over: "limit", "silent", "lost" or "interrupted"


@dataclass(frozen=True)
class Done:
    """A recording whose file can be copied."""

    file: str  # its name in the helper's audio folder
    seconds: float
    ended: str | None
    bytes: int  # the size of the file
    whole: bool  # False when it is clearly shorter than what was recorded


def ready(ctx: rpc.Context, seconds: int) -> Ready:
    """The microphones and what is kept. Raises Refused when no recording of this length can start."""
    def work():
        reply = _ask(ctx, "/ready", {"seconds": seconds})
        return Ready([Mic(**m) for m in reply["mics"]], _kept(reply))

    return _run(ctx, work)


def mics(ctx: rpc.Context) -> list[Mic]:
    return _run(ctx, lambda: [Mic(**m) for m in _ask(ctx, "/mics", {})["mics"]])


def start(ctx: rpc.Context, mic: Mic, seconds: int) -> Started:
    """Switches the microphone on. Refused and Down mean that it stayed off; after any other error it may be on."""
    def work():
        reply = _ask(ctx, "/start", {"mic": mic.id, "seconds": seconds})
        return Started(_id(reply["recording"]), str(reply["started"]), str(reply["until"]))

    return _run(ctx, work)


def stop(ctx: rpc.Context, recording: str) -> Done:
    return _run(ctx, lambda: _done(_ask(ctx, "/stop", {"recording": recording}, PACK_TIMEOUT)))


def kept(ctx: rpc.Context, timeout: float = TIMEOUT) -> tuple[list[Kept], bool]:
    """What is kept, and whether there is one more that still runs or is being saved."""
    def work():
        reply = _ask(ctx, "/kept", {}, timeout)
        return _kept(reply), reply["busy"] is True

    return _run(ctx, work)


def pack(ctx: rpc.Context, recording: str) -> Done:
    """Makes the file of a kept recording."""
    return _run(ctx, lambda: _done(_ask(ctx, "/pack", {"recording": recording}, PACK_TIMEOUT)))


def forget(ctx: rpc.Context, recording: str):
    """Deletes what the helper has of a recording, for good."""
    def work():
        try:
            _ask(ctx, "/forget", {"recording": recording})
        except Unknown:  # already gone
            pass

    _run(ctx, work)


def leave(ctx: rpc.Context, recording: str) -> bool | None:
    """Gives the recording up, also after a cancel, when plugkit sends nothing any more: ends it as interrupted if it
    still runs, and lets other commands see what is kept of it. Whether that is anything; None without a clear answer in
    time. Raises Unknown when the helper does not know the recording."""
    answers: list[bool] = []
    unknown = threading.Event()

    def work():
        try:
            status, reply = _plain(ctx, "/leave", {"recording": recording}, LEAVE)
            if status == 200:
                answers.append(reply["kept"] is True)
            elif status == 410:
                unknown.set()
        except Exception:  # whatever it is, the caller can only say that there was no answer
            pass

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    thread.join(LEAVE)  # the timeout above is for each step of the request, this one for all of it
    if unknown.is_set():
        raise Unknown("the helper does not know this recording")
    return answers[0] if answers else None


class Watch:
    """Asks for the state of a recording from a thread of its own, also while a question to the user is open. The helper
    takes that as the sign that somebody is still there, and hides the recording from other commands until it is saved. So
    a failed request is only tried again, and the end of the recording does not end the questions."""

    def __init__(self, ctx: rpc.Context, recording: str):
        self.state = State(0.0, None)  # the latest answer
        self.unknown = False  # the helper does not know the recording: it was started again
        self._ctx, self._recording = ctx, recording
        self._answered = time.monotonic()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    @property
    def gone(self) -> bool:
        return self.state.ended is None and time.monotonic() - self._answered > GONE

    def __enter__(self) -> Watch:
        self._thread.start()
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        self._stop.set()
        self._thread.join(0.2)  # a request that hangs must not delay the last word; the thread ends after it

    def _run(self):
        while True:
            try:
                status, reply = _plain(self._ctx, "/state", {"recording": self._recording}, WATCH)
                if status == 200:
                    self.state = State(float(reply["seconds"]), reply["ended"])
                    self._answered = time.monotonic()
                elif status == 410:
                    self.unknown = True
            except Exception:  # this thread must not die: the helper would end the recording
                pass
            if self._stop.wait(EVERY):
                return


def _run[T](ctx: rpc.Context, work) -> T:
    return cancel.run_worker(work, (), ctx.call, "record")


def _id(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(ID, value, re.ASCII):
        raise _unreadable()
    return value


def _kept(reply: dict) -> list[Kept]:
    return [Kept(_id(k["recording"]), str(k["started"]), float(k["seconds"])) for k in reply["kept"]]


def _done(reply: dict) -> Done:
    file = reply["file"]
    if not isinstance(file, str) or not re.fullmatch(rf"{ID}\.m4a", file, re.ASCII):
        raise _unreadable()
    return Done(file, float(reply["seconds"]), reply["ended"], int(reply["bytes"]), reply["whole"] is True)


def _unreadable() -> Failure:
    return Failure("the record helper sent an answer that cannot be read")


def _ask(ctx: rpc.Context, path: str, body: dict, timeout: float = TIMEOUT) -> dict:
    """One POST that a cancel ends; gives the JSON answer, or raises Refused with the helper's reason."""
    base = _base()
    token = _token(ctx)
    _probe(base, ctx.call)
    status, data = net.request(base, path, json.dumps(body).encode(), ctx.call, service="record", var=URL_VAR,
                               start=START, read_timeout=timeout, max_reply=MAX_REPLY,
                               content_type="application/json", headers={"X-Dock-Token": token})
    reply = _parsed(data)
    if status == 200:
        return reply
    if status == 401:
        raise Refused(f"the record helper that runs is not the one of this plugin: run `{RESTART}`, then the command "
                      "again")
    raise (Unknown if status == 410 else Refused)(clean(str(reply.get("error")), 500))


def _plain(ctx: rpc.Context, path: str, body: dict, timeout: float) -> tuple[int, dict]:
    """One POST that a cancel does not end; gives the status and the JSON answer."""
    parts = urllib.parse.urlsplit(_base())
    conn = http.client.HTTPConnection(parts.hostname or "", parts.port, timeout=timeout)
    try:
        conn.request("POST", path, json.dumps(body).encode(),
                     {"Content-Type": "application/json", "X-Dock-Token": _token(ctx)})
        resp = conn.getresponse()
        return resp.status, _parsed(resp.read(MAX_REPLY))
    finally:
        conn.close()


def _parsed(data: bytes) -> dict:
    try:
        reply = json.loads(data)
    except ValueError:
        reply = None
    if not isinstance(reply, dict):
        raise _unreadable()
    return reply


def _base() -> str:
    base = os.environ.get(URL_VAR) or DEFAULT_URL
    net.check_url(base, URL_VAR)
    return base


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
