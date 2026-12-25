"""llm.chat: a plugin's model call, routed by the host to the one dev.dock.llm of the run. See protocol/PROTOCOL.md.

The caller's request is answered later (a Deferred), so the host keeps pumping every plugin meanwhile. The broker
starts dev.dock.llm on the first call, sends it one `invoke chat` at a time, and finishes the caller's Deferred when
the reply comes. Everything here runs on the thread that pumps the session's hub; the text is never logged.
"""

from __future__ import annotations

import base64
import collections
import json
from dataclasses import dataclass
from typing import TYPE_CHECKING

from hostkit.manifest import ManifestError
from hostkit.process import CANCELLED, Deferred, PluginError, PluginProcess

if TYPE_CHECKING:
    from hostkit.lifecycle import Session

__all__ = ["Deferred", "LlmBroker"]

LLM_ID = "dev.dock.llm"
NOT_INSTALLED = "dev.dock.llm is not installed: run dock plugin install plugins/llm"
CRASHED = "dev.dock.llm stopped unexpectedly"
FAILED = "the llm plugin failed"
TOO_OLD = f"{LLM_ID} is too old for images: run dock plugin install plugins/llm"
MAX_IMAGE = 2_000_000  # bytes, decoded
MAX_SYSTEM, MAX_TEXT, MAX_FORMAT = 64_000, 256_000, 64_000  # UTF-8 bytes; KB = 1000 bytes, as the spec says
ERROR_MAX = 300
OPTIONS = (("model", str, "a string"), ("num_ctx", int, "an integer"), ("timeout", int, "an integer"))


@dataclass
class Job:
    caller: PluginProcess
    inputs: dict
    answer: Deferred
    started: bool = False  # an llm was started for it: a second start fails it instead (no loop)
    proc: PluginProcess | None = None  # the llm it was sent to


def _size(value: str) -> int:
    return len(value.encode("utf-8", "surrogatepass"))


def _image(value) -> str:
    """`value` when it is the base64 of a JPEG, PNG or WEBP within the limit, else PluginError(-32602). The messages
    never quote it."""
    if not isinstance(value, str):
        raise PluginError("image must be a string", -32602)
    over = f"image is over {MAX_IMAGE // 1_000_000} MB"
    if len(value) > (MAX_IMAGE + 2) // 3 * 4:  # before decoding
        raise PluginError(over, -32602)
    try:
        data = base64.b64decode(value, validate=True)
    except ValueError:
        raise PluginError("image is not valid base64", -32602) from None
    if len(data) > MAX_IMAGE:
        raise PluginError(over, -32602)
    webp = data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    if not (data.startswith((b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n")) or webp):
        raise PluginError("image must be a JPEG, PNG or WEBP", -32602)
    return value


def checked(params: dict) -> dict:
    """The chat inputs for dev.dock.llm, or PluginError(-32602) for a wrong type or a value over the limits."""
    inputs = {}
    for name, limit in (("system", MAX_SYSTEM), ("text", MAX_TEXT)):
        value = params.get(name)
        if not isinstance(value, str):
            raise PluginError(f"llm.chat needs {name} as a string", -32602)
        if _size(value) > limit:
            raise PluginError(f"{name} is over {limit // 1000} KB", -32602)
        inputs[name] = value
    schema = params.get("format")
    if schema is not None:
        if not isinstance(schema, dict):
            raise PluginError("format must be a JSON object", -32602)
        text = json.dumps(
            schema, ensure_ascii=False, separators=(",", ":")
        )  # the llm's format input is a string
        if _size(text) > MAX_FORMAT:
            raise PluginError(f"format is over {MAX_FORMAT // 1000} KB", -32602)
        inputs["format"] = text
    for (
        name,
        kind,
        what,
    ) in OPTIONS:  # the type is checked here, before a start; the range is the llm's to check
        value = params.get(name)
        if value is None:
            continue
        if not isinstance(value, kind) or isinstance(value, bool):
            raise PluginError(f"{name} must be {what}", -32602)
        inputs[name] = value
    if params.get("image") is not None:
        inputs["image"] = _image(params["image"])
    return inputs


class _Forwarding:
    """The UI dev.dock.llm gets: its bar and log go to the caller of the running chat; nothing else is shown."""

    def __init__(self, broker: LlmBroker):
        self.broker = broker

    def handlers(self) -> dict:
        return {"bar": self.broker._bar, "log": self.broker._log}


class LlmBroker:
    def __init__(self, session: Session):
        self.session = session
        self.proc: PluginProcess | None = None
        self.started: list[PluginProcess] = []
        self.queue: collections.deque[Job] = collections.deque()
        self.running: Job | None = None
        self.last_error: str | None = None
        self._kicked = False
        self._starting = False

    # requests ------------------------------------------------------------------
    def submit(self, caller: PluginProcess, params: dict) -> Deferred:
        inputs = checked(params)  # before anything starts
        if "image" in inputs:
            self._require_image_input()
        job = Job(caller, inputs, Deferred())
        self.queue.append(job)
        self._kick()
        return job.answer

    def _require_image_input(self) -> None:
        """An older dev.dock.llm ignores unknown inputs, so the model would answer about a picture it never saw."""
        if LLM_ID not in self.session.store.index():
            return  # the start says so
        try:
            chat = self.session.store.get(LLM_ID).command("chat")
        except ManifestError:
            return  # the start says what is wrong with it
        if chat is None or not any(spec.name == "image" for spec in chat.inputs or []):
            raise PluginError(TOO_OLD, -32000)

    def _kick(self) -> None:
        """Run the next job on the next pump, after the caller's Deferred is in place."""
        if not self._kicked:
            self._kicked = True
            self.session.hub.inbox.put((None, "call", self._next))

    def _next(self) -> None:
        self._kicked = False
        if self.running is not None or self._starting:
            return
        while self.queue and self.queue[0].answer.done:
            self.queue.popleft()
        if not self.queue:
            return
        if self.proc is None or not self.proc.alive():
            head = self.queue[0]
            if head.started:  # the llm started for it is dead already: no second start for the same call
                self.queue.popleft()
                head.answer.fail(-32000, CRASHED)
                self._kick()
                return
            head.started = True
            if not self._start():
                return
            self._kick()  # the queue may have changed while it started (a caller gone, a cancel)
            return
        job = self.queue.popleft()
        try:
            req_id = self.proc.send_request("invoke", {"command": "chat", "inputs": job.inputs, "cwd": "/"})
        except PluginError:
            job.answer.fail(-32000, CRASHED)
            self.proc = None
            self._kick()
            return
        job.proc = self.proc
        self.running, self.last_error = job, None
        self.proc.on_reply[req_id] = lambda msg: self._replied(job, msg)

    def _start(self) -> bool:
        """Start dev.dock.llm; on failure every queued call fails with why. Cancelled (KeyboardInterrupt) goes on."""
        self._starting = True
        try:
            if LLM_ID not in self.session.store.index():
                self._fail_queued(-32000, NOT_INSTALLED)
                return False
            proc = self.session.start(self.session.store.get(LLM_ID), _Forwarding(self), work_dir=None)
        except KeyboardInterrupt:
            self._fail_queued(CANCELLED, "cancelled")
            raise
        except Exception as e:
            self._fail_queued(-32000, f"{LLM_ID} did not start: {e}"[:ERROR_MAX])
            return False
        finally:
            self._starting = False
        self.proc = proc
        self.started.append(proc)
        return True

    def _replied(self, job: Job, msg: dict) -> None:
        if self.running is job:
            self.running = None
        error = msg.get("error")
        result = msg.get("result")
        if error is not None:
            err = error if isinstance(error, dict) else {}
            code = err.get("code")
            job.answer.fail(
                code if isinstance(code, int) and not isinstance(code, bool) else -32000,
                str(err.get("message", FAILED))[:ERROR_MAX],
            )
        elif (
            isinstance(result, dict)
            and result.get("exit_code") == 0
            and isinstance(result.get("outputs"), dict)
        ):
            job.answer.resolve(result["outputs"])
        else:
            job.answer.fail(-32000, self.last_error or FAILED)
        self.last_error = None
        self._kick()

    # what dev.dock.llm says while it works -----------------------------------------
    def _bar(self, p: dict) -> None:
        """Shown as the caller's own bar: the id its initialize answered (the plugkit kit's bar id), and never
        `done`, which dev.dock.llm sends after each chat while the caller's work goes on."""
        job = self.running
        handler = job.caller.handlers.get("bar") if job and not job.caller.exited else None
        if handler:
            bar_id = job.caller.name if job.caller.name is not None else job.caller.manifest.id
            handler({**{k: v for k, v in p.items() if k != "done"}, "id": bar_id})

    def _log(self, p: dict) -> None:
        if p.get("level") == "error":  # the failure's message: it becomes the caller's error, not a log line
            self.last_error = str(p.get("message"))[:ERROR_MAX]
            return
        job = self.running
        handler = job.caller.handlers.get("log") if job and not job.caller.exited else None
        if handler:
            handler(p)

    # ending -----------------------------------------------------------------------
    def _fail_queued(self, code: int, message: str, caller: PluginProcess | None = None) -> None:
        for job in [j for j in self.queue if caller is None or j.caller is caller]:
            self.queue.remove(job)
            job.answer.fail(code, message)

    def _cancel_running(self, caller: PluginProcess | None = None) -> None:
        job = self.running
        if job is None or (caller is not None and job.caller is not caller):
            return
        if self.proc is not None and self.proc.alive():
            try:
                self.proc.notify("cancel")  # its reply then starts the next job
            except PluginError:
                pass
        job.answer.fail(CANCELLED, "cancelled")

    def cancel(self, caller: PluginProcess) -> None:
        """The caller is gone or cancelled: its queued calls fail -32800, and its running one is cancelled."""
        self._fail_queued(CANCELLED, "cancelled", caller)
        self._cancel_running(caller)

    def cancel_all(self) -> None:
        self._fail_queued(CANCELLED, "cancelled")
        self._cancel_running()

    def gone(self, proc: PluginProcess) -> None:
        """A process of the session exited or was stopped."""
        if proc in self.started:
            if proc is self.proc:
                self.proc = None
            job = self.running
            if job is not None and job.proc is proc:
                self.running = None
                job.answer.fail(-32000, CRASHED)
            proc.on_reply.clear()
            self._kick()
        else:
            self.cancel(proc)

    def close(self) -> None:
        """The run ended: fail what is left and stop every dev.dock.llm it started."""
        self.cancel_all()
        started, self.started, self.proc, self.running = self.started, [], None, None
        first: BaseException | None = None
        for proc in started:
            try:
                self.session.stop_proc(proc)
            except BaseException as e:  # the others must still stop
                first = first or e
        if first is not None:
            raise first
