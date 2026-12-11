"""Records of flow runs, so a failed or interrupted run can be resumed.

Under `<dock home>/flows/` a run `<name>` is a work folder `<name>/` (mounted read-write into the steps), a record
`<name>.run.json` and a lock `<name>.lock`. The record and the lock sit beside the folder, never inside it: a plugin
can write to the folder, and what a later resume runs or skips must not be in its reach. The lock is an flock held by
the dock process for the run's whole life (the kernel drops it on any death), so "still running" needs no pid.

Pure filesystem: nothing here starts a process or prints. Every method that takes a run name checks it first and
builds paths only as `root / name...`.
"""

from __future__ import annotations

import calendar
import contextlib
import errno
import fcntl
import json
import math
import os
import re
import resource
import secrets
import shlex
import shutil
import stat
import time
import tomllib
from dataclasses import dataclass, fields, replace
from pathlib import Path

from hostkit import flow
from hostkit.uimsg import sanitize

NAME = re.compile(r"\d{8}T\d{6}Z-[0-9a-f]{8}", re.ASCII)
_TEMP = re.compile(rf"({NAME.pattern})\.run\.json\..+\.tmp", re.ASCII)
VERSION = 1
MAX_OUTPUT_BYTES = 1 << 20  # one step's outputs, JSON-encoded
MAX_FILES = 1000  # file marks per step
MAX_RECORD_BYTES = 64 << 20  # refuse to read a larger record
MAX_LABEL = 200
_MAX_DEPTH = 8
_MAX_CANDIDATE = 4096
_MAX_UNIQUE = 20000  # distinct candidate strings looked at per step
MARKS_SECONDS = 2.0  # stall guard for the marks of one step; the caps decide normal cases
_MAX_NEST = 64  # nesting of a step's outputs that is recorded
_LOCK_TRIES = 10  # a claim waits about 100 ms for a probe to let go
_STATUSES = ("running", "failed", "interrupted", "done")
_KINDS = ("run", "do")
IN_SOURCES = ("--in", "[paths] in", "current folder")  # where a recorded in folder may have come from
OUT_SOURCES = ("--out", "[paths] out", "current folder")


class RunError(Exception):
    """One-line reason; callers sanitize before printing."""


@dataclass(frozen=True)
class FileMark:
    path: str
    size: int
    mtime_ns: int
    is_dir: bool


@dataclass(frozen=True)
class StepRecord:
    outputs: dict
    files: tuple[FileMark, ...]
    reusable: bool


@dataclass(frozen=True)
class Record:
    """A run's record. The label, the reason, the params and the step outputs come from the user or a plugin: untrusted
    text the caller must sanitize before printing."""

    name: str
    label: str
    kind: str  # "run" | "do"
    flow: str  # flow.to_toml(f)
    params: dict  # the typed params, kept apart from the flow
    in_dir: str | None
    out_dir: str
    in_source: str
    out_source: str
    start_dir: str
    keep: bool
    created: float
    status: str  # "running" | "failed" | "interrupted" | "done"
    failed_step: int | None
    reason: str | None
    ended: float | None
    steps: tuple[StepRecord, ...]  # finished steps, in order


@dataclass(frozen=True)
class Listed:
    """One line of the listing. `label` is untrusted text the caller must sanitize before printing."""

    name: str
    status: str  # failed | interrupted | running | done | no record | unreadable
    done: int | None
    total: int | None
    created: float
    label: str | None
    has_folder: bool


class Lock:
    """The open lock file of a run; the flock is held until release() (or the process ends)."""

    def __init__(self, fd: int):
        self._fd: int | None = fd

    def release(self) -> None:
        if self._fd is not None:
            os.close(self._fd)  # drops the flock
            self._fd = None

    def __enter__(self) -> Lock:
        return self

    def __exit__(self, *_exc) -> None:
        self.release()


def check_name(name: str) -> str:
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise RunError("not a flow run name")
    return name


def new_name(now: float | None = None) -> str:
    """A run name: UTC time and a random suffix."""
    return f"{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime(now))}-{secrets.token_hex(4)}"


# marks and the reuse check ---------------------------------------------------------
def _inside(path: str, base: str) -> bool:
    return path != base and path.startswith(base.rstrip(os.sep) + os.sep)


def _strings(value, depth: int = 0):
    if isinstance(value, str):
        yield value
    elif depth < _MAX_DEPTH:
        if isinstance(value, dict):
            for v in value.values():
                yield from _strings(v, depth + 1)
        elif isinstance(value, list):
            for v in value:
                yield from _strings(v, depth + 1)


def _too_deep(value) -> bool:
    """True when dicts and lists are nested more than _MAX_NEST levels (the outputs dict is level 1); no recursion."""
    stack = [(value, 1)]
    while stack:
        v, level = stack.pop()
        if isinstance(v, dict):
            children = v.values()
        elif isinstance(v, list):
            children = v
        else:
            continue
        if level > _MAX_NEST:
            return True
        stack.extend((c, level + 1) for c in children)
    return False


def _resolve(path: str) -> str | None:
    """The real path, or None when it cannot be resolved. `os.stat` goes first: the kernel gives up on a long symlink
    chain (ELOOP) after a few dozen hops, where `realpath` would walk them all in Python."""
    try:
        os.stat(path)
        return os.path.realpath(path)
    except OSError, ValueError:
        return None


def _marks(outputs: dict, work: Path, out: Path) -> list[FileMark] | None:
    """The file marks of a step's outputs; None when there are more than MAX_FILES marks, _MAX_UNIQUE candidates,
    2 * MAX_FILES paths that exist but are not marked, or when it takes longer than MARKS_SECONDS.

    The budget is checked between candidates: one lstat of a path on a hung mount can still block. Accepted."""
    deadline = time.monotonic() + MARKS_SECONDS
    bases = [os.path.realpath(work), os.path.realpath(out)]
    folders = {os.path.normpath(work), os.path.normpath(out)}
    found: dict[str, FileMark] = {}
    seen: set[str] = set()
    skipped = 0
    for s in _strings(outputs):
        if time.monotonic() >= deadline:
            return None
        if not s or len(s) > _MAX_CANDIDATE or "\0" in s or s in seen:
            continue
        seen.add(s)
        if len(seen) > _MAX_UNIQUE:
            return None
        options = [s] if os.path.isabs(s) else [os.path.join(out, s), os.path.join(work, s)]
        for path in options:
            if path in found:
                break
            if os.path.normpath(path) in folders:  # the folder itself is never a mark
                continue
            try:
                st = os.lstat(path)
            except OSError, ValueError:
                continue
            real = _resolve(path)
            if (
                real is None
                or not (stat.S_ISREG(st.st_mode) or stat.S_ISDIR(st.st_mode) or stat.S_ISLNK(st.st_mode))
                or not any(_inside(real, b) for b in bases)
            ):
                skipped += 1
                if skipped > 2 * MAX_FILES:
                    return None
                continue
            found[path] = FileMark(path, st.st_size, st.st_mtime_ns, stat.S_ISDIR(st.st_mode))
            if len(found) > MAX_FILES:
                return None
            break
    return list(found.values())


def resume_point(rec: Record) -> tuple[int, str | None]:
    """The first step that has to run again and why (None when every step is reusable); `len(steps) + 1` with no
    reason when all finished steps are. Only `os.lstat` is used: no file is opened. The reason names paths a plugin
    chose; they are passed through `sanitize`, but it is untrusted text: the caller sanitizes what it prints."""
    for n, step in enumerate(rec.steps, 1):
        if not step.reusable:
            return n, f"step {n}: its outputs were not recorded"
        for m in step.files:
            try:
                st = os.lstat(m.path)
            except OSError:
                return n, f"step {n}: {sanitize(m.path)} is missing"
            if stat.S_ISDIR(st.st_mode) != m.is_dir:
                return n, f"step {n}: {sanitize(m.path)} has changed"
            if not m.is_dir and (st.st_size != m.size or st.st_mtime_ns != m.mtime_ns):
                return n, f"step {n}: {sanitize(m.path)} has changed"
    return len(rec.steps) + 1, None


# decoding --------------------------------------------------------------------------
def _num(v) -> bool:
    if not isinstance(v, (int, float)) or isinstance(v, bool):
        return False
    try:
        return math.isfinite(v)
    except OverflowError:  # an int too big for a float
        return False


def _int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _opt_str(v) -> bool:
    return v is None or isinstance(v, str)


def _mark(raw) -> FileMark:
    if not (
        isinstance(raw, dict)
        and isinstance(raw.get("path"), str)
        and "\0" not in raw["path"]
        and _int(raw.get("size"))
        and _int(raw.get("mtime_ns"))
        and isinstance(raw.get("is_dir"), bool)
    ):
        raise ValueError("mark")
    return FileMark(raw["path"], raw["size"], raw["mtime_ns"], raw["is_dir"])


def _step_record(raw) -> StepRecord:
    if not (
        isinstance(raw, dict)
        and isinstance(raw.get("outputs"), dict)
        and isinstance(raw.get("files"), list)
        and len(raw["files"]) <= MAX_FILES
        and isinstance(raw.get("reusable"), bool)
    ):
        raise ValueError("step")
    return StepRecord(raw["outputs"], tuple(_mark(m) for m in raw["files"]), raw["reusable"])


def _decode(name: str, raw) -> Record:
    if not isinstance(raw, dict) or raw.get("v") != VERSION or raw.get("name") != name:
        raise ValueError("header")
    steps = raw.get("steps")
    failed = raw.get("failed_step")
    ok = (
        isinstance(raw.get("label"), str)
        and raw.get("kind") in _KINDS
        and isinstance(raw.get("flow"), str)
        and isinstance(raw.get("params"), dict)
        and _opt_str(raw.get("in_dir"))
        and all(isinstance(raw.get(k), str) for k in ("out_dir", "in_source", "out_source", "start_dir"))
        and raw["in_source"] in IN_SOURCES
        and raw["out_source"] in OUT_SOURCES
        and not any("\0" in (raw.get(k) or "") for k in ("in_dir", "out_dir", "start_dir"))
        and isinstance(raw.get("keep"), bool)
        and _num(raw.get("created"))
        and raw.get("status") in _STATUSES
        and (failed is None or (_int(failed) and 1 <= failed <= flow.MAX_STEPS + 1))
        and _opt_str(raw.get("reason"))
        and (raw.get("ended") is None or _num(raw["ended"]))
        and isinstance(steps, list)
        and len(steps) <= flow.MAX_STEPS
    )
    if not ok or len(steps) > _flow_steps(raw["flow"]):
        raise ValueError("fields")
    return Record(
        name,
        raw["label"],
        raw["kind"],
        raw["flow"],
        raw["params"],
        raw["in_dir"],
        raw["out_dir"],
        raw["in_source"],
        raw["out_source"],
        raw["start_dir"],
        raw["keep"],
        raw["created"],
        raw["status"],
        failed,
        raw["reason"],
        raw["ended"],
        tuple(_step_record(s) for s in steps),
    )


def _flow_steps(text: str) -> int:
    """The number of steps of the recorded flow text; ValueError when it does not parse as a flow."""
    try:
        return len(flow.from_json(tomllib.loads(text)).steps)
    except ValueError, TypeError, KeyError, RecursionError, flow.FlowError:
        raise ValueError("flow") from None


def _encode(rec: Record) -> str:
    """The record as JSON, built by hand: `dataclasses.asdict` recurses into the outputs."""
    raw = {f.name: getattr(rec, f.name) for f in fields(rec) if f.name != "steps"}
    raw["steps"] = [
        {
            "outputs": s.outputs,
            "files": [
                {"path": m.path, "size": m.size, "mtime_ns": m.mtime_ns, "is_dir": m.is_dir} for m in s.files
            ],
            "reusable": s.reusable,
        }
        for s in rec.steps
    ]
    return json.dumps({"v": VERSION, **raw})


# the store -------------------------------------------------------------------------
def _stamp(name: str) -> float:
    try:
        return float(calendar.timegm(time.strptime(name[:16], "%Y%m%dT%H%M%SZ")))
    except ValueError:
        return 0.0


def _same_folder(recorded: str | None, wanted: str | None) -> bool:
    if recorded is None or wanted is None:
        return False
    try:
        return os.path.realpath(recorded) == os.path.realpath(wanted)
    except OSError, ValueError:
        return False


def _is_file_at(fd: int, path: Path) -> bool:
    """Whether the open `fd` is still the file at `path` (not unlinked, not replaced)."""
    try:
        mine, there = os.fstat(fd), os.stat(path)
    except OSError:
        return False
    return mine.st_nlink > 0 and (mine.st_dev, mine.st_ino) == (there.st_dev, there.st_ino)


_Listing = list[Listed]  # `Runs.list` shadows the builtin inside the class body
_Paths = list[Path]


class Runs:
    def __init__(self, home: Path):
        self.root = Path(home) / "flows"

    # paths: built only as root / name...
    def work(self, name: str) -> Path:
        return self.root / check_name(name)

    def record_path(self, name: str) -> Path:
        return self.root / f"{check_name(name)}.run.json"

    def lock_path(self, name: str) -> Path:
        return self.root / f"{check_name(name)}.lock"

    def _lock(self, path: Path, create: bool, tries: int = 1) -> Lock | None:
        """The flock of `path`, or None when it does not exist (and `create` is off) or stays held after `tries`
        attempts 10 ms apart. Any other OSError is raised. A lock file that another process deleted between the open
        and the flock is not a lock: the open is done again, a few times, then RunError (`create`) or None."""
        flags = os.O_RDWR | (os.O_CREAT if create else 0)
        for _round in range(_LOCK_TRIES):
            try:
                fd = os.open(path, flags, 0o600)  # not inheritable: children never hold it
            except FileNotFoundError:
                return None
            try:
                for attempt in range(tries):
                    try:
                        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        if attempt < tries - 1:
                            time.sleep(0.01)
                        continue
                    if _is_file_at(fd, path):
                        return Lock(fd)
                    break  # unlinked under us: open again
                else:
                    os.close(fd)
                    return None  # held
            except BaseException:
                os.close(fd)
                raise
            os.close(fd)
        if create:
            raise RunError("could not lock the run")
        return None

    def new(self, name: str | None = None) -> tuple[Path, Lock]:
        """A fresh private work folder named by UTC time and a random suffix, with its lock held: the lock file is
        made first, then the 0700 folder. With `name` (picked by a parent that stores it before the child starts) that
        name is used: it must be a run name and nothing of it (folder, record, lock file) may exist."""
        self.root.mkdir(parents=True, exist_ok=True)
        if name is None:
            name = new_name()
        else:
            check_name(name)
            if any(
                os.path.lexists(p) for p in (self.work(name), self.record_path(name), self.lock_path(name))
            ):
                raise RunError("run name is taken")
        lock = self._lock(self.lock_path(name), True, _LOCK_TRIES)
        if lock is None:  # a fresh random name that is already locked: not a real case
            raise RunError("could not lock a new run")
        folder = self.work(name)
        try:
            folder.mkdir(mode=0o700)
            folder.chmod(0o700)  # whatever the umask
        except BaseException:
            lock.release()
            with contextlib.suppress(OSError):
                self.lock_path(name).unlink()
            raise
        return folder, lock

    def claim(self, name: str) -> Lock | None:
        """The run's lock, or None when another process holds it (after about 100 ms: a `list` probe may hold it for
        an instant). Made on demand (an older run has none); RunError when the run has neither folder nor record."""
        path = self.lock_path(name)
        if not (os.path.lexists(self.work(name)) or os.path.lexists(self.record_path(name))):
            if self._running(name):  # a run still starting: only its held lock file exists
                return None
            raise RunError("no such run")
        return self._lock(path, True, _LOCK_TRIES)

    # the record
    def _write(self, rec: Record) -> None:
        path = self.record_path(rec.name)
        tmp = (
            self.root / f"{path.name}.{secrets.token_hex(4)}.tmp"
        )  # carries the run name: forget() finds leftovers
        try:
            text = _encode(rec)
        except (RecursionError, ValueError) as e:
            raise RunError(f"cannot record the run: {e}") from e
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(text)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        except BaseException:
            with contextlib.suppress(OSError):
                tmp.unlink()
            raise

    def begin(
        self,
        name: str,
        *,
        label: str,
        kind: str,
        flow_text: str,
        params: dict,
        in_dir: str | None,
        out_dir: str,
        in_source: str,
        out_source: str,
        start_dir: str,
        keep: bool,
    ) -> None:
        """Write the record: status "running", no steps."""
        check_name(name)
        if kind not in _KINDS:
            raise RunError("bad kind")
        try:
            _flow_steps(flow_text)
        except ValueError:
            raise RunError("the flow text does not parse") from None
        if _too_deep(params):  # `load` could not read it back
            raise RunError("params are nested too deeply")
        label = label[:MAX_LABEL]
        now = time.time()
        rec = Record(
            name,
            label,
            kind,
            flow_text,
            params,
            in_dir,
            out_dir,
            in_source,
            out_source,
            start_dir,
            keep,
            now,
            "running",
            None,
            None,
            None,
            (),
        )
        try:
            self._write(rec)
        except (TypeError, ValueError) as e:
            raise RunError(f"cannot record the run: {e}") from e

    def load(self, name: str) -> Record:
        path = self.record_path(name)
        try:
            st = os.lstat(path)
        except FileNotFoundError:
            raise RunError("no record") from None
        except OSError:
            raise RunError("unreadable record") from None
        if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_RECORD_BYTES:
            raise RunError("unreadable record")
        try:
            raw = json.loads(path.read_bytes())
            return _decode(name, raw)
        except OSError, ValueError, TypeError, KeyError, RecursionError:
            raise RunError("unreadable record") from None

    def step_done(self, name: str, n: int, outputs: dict) -> str | None:
        """Record that step `n` finished with `outputs`; returns a warning line when the step cannot be reused."""
        rec = self.load(name)
        if n > flow.MAX_STEPS:
            raise RunError(f"step {n} is past the limit of {flow.MAX_STEPS} steps")
        if n != len(rec.steps) + 1:
            raise RunError(f"step {n} is not the next step to record")
        if n > _flow_steps(rec.flow):  # `load` would refuse the record
            raise RunError(f"step {n} is past the end of the flow")
        step: StepRecord | None = None
        try:
            if not _too_deep(outputs) and len(json.dumps(outputs)) <= MAX_OUTPUT_BYTES:
                marks = _marks(outputs, self.work(name), Path(rec.out_dir))
                if marks is not None:
                    step = StepRecord(outputs, tuple(marks), True)
        except TypeError, ValueError, RecursionError:
            pass
        warning = None
        if step is None:
            step = StepRecord({}, (), False)
            warning = f"step {n}: its outputs could not be recorded; a resume will run it again"
        self._write(replace(rec, steps=(*rec.steps, step)))
        return warning

    def reopen(self, name: str, first: int, keep: bool) -> None:
        """Start the run again at step `first`: later steps are cut, status "running", failure fields cleared."""
        rec = self.load(name)
        if not 1 <= first <= len(rec.steps) + 1:
            raise RunError(f"cannot restart at step {first}")
        cut = rec.steps[: first - 1]
        self._write(
            replace(rec, steps=cut, status="running", failed_step=None, reason=None, ended=None, keep=keep)
        )

    def finish(
        self, name: str, status: str, failed_step: int | None = None, reason: str | None = None
    ) -> None:
        if status not in _STATUSES or status == "running":
            raise RunError("bad status")
        if failed_step is not None and not 1 <= failed_step <= flow.MAX_STEPS + 1:
            raise RunError("bad failed step")
        rec = self.load(name)
        self._write(replace(rec, status=status, failed_step=failed_step, reason=reason, ended=time.time()))

    def _temps(self, name: str) -> _Paths:
        """The temp files a crashed record write of this run left."""
        prefix = f"{self.record_path(name).name}."
        try:
            with os.scandir(self.root) as it:
                return [
                    self.root / e.name for e in it if e.name.startswith(prefix) and e.name.endswith(".tmp")
                ]
        except FileNotFoundError:
            return []

    def forget(self, name: str) -> None:
        """Unlink the record, the lock file and any temp file a crashed write left (a run that left no folder)."""
        try:
            temps = self._temps(name)
        except OSError as e:
            raise RunError(f"cannot delete: {e.strerror or e}") from e
        for path in [self.record_path(name), self.lock_path(name), *temps]:
            try:
                path.unlink()
            except FileNotFoundError:
                pass
            except OSError as e:
                raise RunError(f"cannot delete: {e.strerror or e}") from e

    # listing and removal
    def _names(self) -> set[str]:
        names: set[str] = set()
        try:
            entries = list(os.scandir(self.root))
        except OSError:
            return names
        for e in entries:
            if e.name.endswith(".run.json"):
                if NAME.fullmatch(e.name[: -len(".run.json")]):
                    names.add(e.name[: -len(".run.json")])
            elif NAME.fullmatch(e.name) and e.is_dir(follow_symlinks=False):
                names.add(e.name)
            elif e.name.endswith(".lock") and NAME.fullmatch(e.name[: -len(".lock")]):
                if e.is_file(follow_symlinks=False):  # a lone lock file: listed so that it can be cleaned up
                    names.add(e.name[: -len(".lock")])
            else:
                m = _TEMP.fullmatch(e.name)
                if m and e.is_file(follow_symlinks=False):  # a crashed record write
                    names.add(m.group(1))
        return names

    def _has_folder(self, name: str) -> bool:
        return self.work(name).is_dir() and not self.work(name).is_symlink()

    def _running(self, name: str) -> bool | None:
        """Whether another process holds the run's lock; None when the lock file cannot be probed."""
        try:
            probe = self._lock(self.lock_path(name), False)  # never creates a lock file
        except OSError:
            return None
        if probe is None:
            return self.lock_path(name).exists()
        probe.release()
        return False

    def list(self) -> _Listing:
        out: _Listing = []
        for name in sorted(self._names(), reverse=True):
            folder = self._has_folder(name)
            running = self._running(name)
            if running is None:
                out.append(Listed(name, "unreadable", None, None, _stamp(name), None, folder))
                continue
            try:
                rec: Record | None = self.load(name)
                problem = None
            except RunError as e:
                rec, problem = None, str(e)
            if rec is None:
                status = "running" if running else ("no record" if problem == "no record" else "unreadable")
                out.append(Listed(name, status, None, None, _stamp(name), None, folder))
                continue
            status = "running" if running else ("interrupted" if rec.status == "running" else rec.status)
            total = _flow_steps(rec.flow)  # `load` has checked that it parses
            out.append(Listed(name, status, len(rec.steps), total, rec.created, rec.label, folder))
        return out

    def _claim_or_leftovers(self, name: str) -> Lock | None:
        """`claim`, except that a name with neither folder nor record but a lock or temp file is locked without making
        a lock file; RunError "no such run" when there is nothing at all. None when the lock is held."""
        try:
            return self.claim(name)
        except RunError:
            if not (os.path.lexists(self.lock_path(name)) or self._temps(name)):
                raise
        lock = self._lock(self.lock_path(name), False, _LOCK_TRIES)
        if lock is None and os.path.lexists(self.lock_path(name)):
            return None  # held
        return lock or Lock(os.open(os.devnull, os.O_RDONLY))  # no lock file: nothing to hold

    def resumable(
        self, name: str, *, flow_text: str, params: dict, in_dir: str | None, out_dir: str
    ) -> tuple[int | None, str | None]:
        """Whether run `name` can be resumed for a job that runs `flow_text` with `params` in these folders: the
        1-based first step to run and None, or None and a short fixed reason. Never raises for a missing, corrupt,
        held or foreign run, and never creates a lock file (the lock is only probed)."""
        try:
            check_name(name)
        except RunError:
            return None, "its run is unreadable"
        running = self._running(name)
        if running is None:
            return None, "its run is unreadable"
        if running:
            return None, "its run is still running"
        try:
            rec = self.load(name)
        except RunError as e:
            return None, "its run is gone" if str(e) == "no record" else "its run is unreadable"
        try:
            if not stat.S_ISDIR(os.lstat(self.work(name)).st_mode):  # lstat: a symlinked folder is refused
                return None, "its run is unreadable"
        except FileNotFoundError:
            return None, "its run is gone"
        except OSError:
            return None, "its run is unreadable"
        if rec.status == "done":
            return None, "its run already finished"
        if rec.flow != flow_text or rec.params != params:
            return None, "its run was for a different flow"
        if (rec.in_dir is None) != (in_dir is None) or not (
            _same_folder(rec.out_dir, out_dir) and (in_dir is None or _same_folder(rec.in_dir, in_dir))
        ):
            return None, "its run used other folders"
        try:
            point, _why = resume_point(rec)
            total = _flow_steps(rec.flow)
        except OSError, ValueError, RecursionError:
            return None, "its run is unreadable"
        if point > total:  # every step is done: nothing is left to run
            return None, "its run already finished"
        return point, None

    def discard(self, name: str) -> bool:
        """Delete a run (folder, record, lock file) that nothing holds; False, never an exception, when the name is
        invalid, the run is missing or held, or it cannot be removed."""
        try:
            self.remove(name)
        except RunError, OSError, ValueError, RecursionError:
            return False
        return True

    def remove(self, name: str) -> None:
        """Delete the folder, the record and the lock file of a run that is not running."""
        folder = self.work(name)
        try:  # before `claim`, which makes a lock file: a refusal must leave nothing behind
            if stat.S_ISLNK(os.lstat(folder).st_mode):
                raise RunError("work folder is a symlink; refusing to delete")
        except FileNotFoundError:
            pass
        except OSError as e:
            raise RunError(f"cannot delete: {e.strerror or e}") from e
        try:
            lock = self._claim_or_leftovers(name)
        except OSError as e:
            raise RunError(f"cannot delete: {e.strerror or e}") from e
        if lock is None:
            raise RunError("is running")
        try:
            if folder.is_symlink():
                raise RunError("work folder is a symlink; refusing to delete")
            if folder.exists():
                with _more_descriptors():
                    _rmtree(folder)
            self.forget(name)
        except OSError as e:
            hint = (
                f"; delete it by hand: rm -rf {shlex.quote(str(folder))}" if e.errno == errno.EMFILE else ""
            )
            raise RunError(f"cannot delete: {e.strerror or e}{hint}") from e
        finally:
            lock.release()


@contextlib.contextmanager
def _more_descriptors():
    """Raise the soft open-file limit while a deep tree is deleted (the walk holds one fd per level), then restore it.
    The first of the hard limit, 65536 and 10240 that the system accepts and that is above the current one is used."""
    try:
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    except OSError, ValueError:
        yield
        return
    raised = False
    if soft != resource.RLIM_INFINITY:
        wanted = ([] if hard == resource.RLIM_INFINITY else [hard]) + [65536, 10240]
        for new in wanted:
            if new <= soft or (hard != resource.RLIM_INFINITY and new > hard):
                continue
            try:
                resource.setrlimit(resource.RLIMIT_NOFILE, (new, hard))
            except OSError, ValueError:
                continue
            raised = True
            break
    try:
        yield
    finally:
        if raised:
            with contextlib.suppress(OSError, ValueError):
                resource.setrlimit(resource.RLIMIT_NOFILE, (soft, hard))


def _rmtree(top: Path) -> None:
    """Delete a work folder, read-only parts included. A plugin can leave a read-only folder, and a tree deeper than
    PATH_MAX, so the folders are made writable through file descriptors (never by path, never through a symlink)
    before `shutil.rmtree`, which is fd based here too."""
    if not _native_chmod() and not _proc_fd_chmod():
        raise RunError("cannot delete: this platform cannot change folder modes safely")
    st = os.lstat(top)
    if not stat.S_ISDIR(st.st_mode):
        raise RunError("cannot delete: work folder is not a folder")
    _make_writable(os.fspath(top), None)
    for _root, dirs, _files, dirfd in os.fwalk(top, follow_symlinks=False):
        for d in dirs:
            try:
                _make_writable(d, dirfd)
            except FileNotFoundError:
                continue
    shutil.rmtree(top)


def _native_chmod() -> bool:
    return os.chmod in os.supports_dir_fd and os.chmod in os.supports_follow_symlinks


def _proc_fd_chmod() -> bool:
    return hasattr(os, "O_PATH") and os.path.isdir("/proc/self/fd")


def _make_writable(name: str, dirfd: int | None) -> None:
    """Add owner rwx to the folder `name` (relative to `dirfd`, or absolute when None) without following a symlink;
    anything that is not a folder is left alone. Linux has no `lchmod`, so there the folder is opened with O_PATH
    (no read permission needed, a symlink opens as itself) and changed through /proc/self/fd."""
    if _native_chmod():
        st = os.stat(name, dir_fd=dirfd, follow_symlinks=False)
        if stat.S_ISDIR(st.st_mode):
            os.chmod(name, stat.S_IMODE(st.st_mode) | 0o700, dir_fd=dirfd, follow_symlinks=False)
        return
    if not _proc_fd_chmod():
        raise RunError("cannot delete: this platform cannot change folder modes safely")
    fd = os.open(name, os.O_PATH | os.O_NOFOLLOW, dir_fd=dirfd)
    try:
        st = os.fstat(fd)
        if stat.S_ISDIR(st.st_mode):
            os.chmod(f"/proc/self/fd/{fd}", stat.S_IMODE(st.st_mode) | 0o700)
    finally:
        os.close(fd)
