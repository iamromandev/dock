"""A persistent queue of dock commands: one JSON file per job under <home>/queue, one runner at a time.

No CLI knowledge here: the store, the id counter and the runner lock.
"""

from __future__ import annotations

import contextlib
import dataclasses
import fcntl
import json
import os
import signal
import sys
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

from hostkit import pidstart

STATUSES = ("queued", "running", "done", "failed", "cancelled")
KILL_AFTER = 5.0  # seconds a left-over child gets after SIGTERM before SIGKILL


class LockHeld(Exception):
    def __init__(self, pid: int):
        super().__init__(f"already running (pid {pid})")
        self.pid = pid


@dataclass
class Job:
    id: int
    args: list[str]
    cwd: str
    in_dir: str | None
    out_dir: str | None
    status: str = "queued"
    created: float = field(default_factory=time.time)
    started: float | None = None
    ended: float | None = None
    exit: int | None = None
    error: str | None = None
    kind: str = "command"
    pid: int | None = None  # the running child's pid, so a later runner can stop it after a crash
    grants: list[str] | None = (
        None  # a flow's approved plugins and permissions (flow.grants_summary), re-checked at run
    )
    lstart: str | None = None  # the child's start time (pidstart.fingerprint): a reused pid is never stopped
    label: str | None = None  # what to show instead of args (a flow job's args name its snapshot)


_FIELDS = {f.name for f in dataclasses.fields(Job)}


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _stop(pid: int, kill_after: float) -> None:
    """SIGTERM, up to kill_after seconds to go, then SIGKILL."""
    with contextlib.suppress(OSError):
        os.kill(pid, signal.SIGTERM)
    deadline = time.monotonic() + kill_after
    while _alive(pid) and time.monotonic() < deadline:
        time.sleep(0.05)
    if _alive(pid):
        with contextlib.suppress(OSError):
            os.kill(pid, signal.SIGKILL)


def _job_id(path: Path) -> int | None:
    stem = path.stem
    return int(stem) if stem.isascii() and stem.isdigit() else None


def _load(path: Path) -> Job:
    """The job in path; ValueError when it is not one (wrong types, id not its file name). Unknown keys are a
    newer version's and are ignored."""
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("not an object")
    job = Job(**{k: v for k, v in data.items() if k in _FIELDS})
    if type(job.id) is not int or job.id != _job_id(path):
        raise ValueError("id does not match the file name")
    if not isinstance(job.args, list) or not all(isinstance(a, str) for a in job.args) or not job.args:
        raise ValueError("args is not a list of strings")
    if not isinstance(job.cwd, str) or job.status not in STATUSES:
        raise ValueError("bad cwd or status")
    for v in (job.in_dir, job.out_dir):
        if v is not None and not isinstance(v, str):
            raise ValueError("bad folder")
    if job.pid is not None and type(job.pid) is not int:
        raise ValueError("bad pid")
    if job.grants is not None and (
        not isinstance(job.grants, list) or not all(isinstance(g, str) for g in job.grants)
    ):
        raise ValueError("bad grants")
    for v in (job.lstart, job.label):
        if v is not None and not isinstance(v, str):
            raise ValueError("bad lstart or label")
    return job


def _warn(path: Path, e: Exception) -> None:
    print(f"dock: queue: skipping unreadable job file {path.name}: {type(e).__name__}", file=sys.stderr)


class Queue:
    def __init__(self, home: Path):
        self.root = Path(home) / "queue"
        self.jobs_dir = self.root / "jobs"
        self.root.parent.mkdir(parents=True, exist_ok=True)
        for d in (self.root, self.jobs_dir):
            d.mkdir(mode=0o700, exist_ok=True)

    def log_path(self, job_id: int) -> Path:
        return self.root / f"{job_id}.log"

    def snapshot_path(self, job_id: int) -> Path:
        """Where a flow job's approved flow is kept: what its runner runs, whatever happens to the file it came from."""
        return self.root / f"{job_id}.flow.toml"

    def _path(self, job_id: int) -> Path:
        return self.jobs_dir / f"{job_id:08d}.json"

    def _write_file(self, path: Path, text: str) -> None:
        tmp = path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)

    def _write(self, job: Job) -> None:
        self._write_file(self._path(job.id), json.dumps(dataclasses.asdict(job)))

    def _next_id(self) -> int:
        """The counter in next_id (so a deleted job's id is never handed out again), at least max+1."""
        ids = [i for p in self.jobs_dir.glob("*.json") if (i := _job_id(p)) is not None]
        try:
            counter = int((self.root / "next_id").read_text().strip())
        except OSError, ValueError:
            counter = 0
        return max(counter, max(ids, default=0) + 1)

    @contextlib.contextmanager
    def _changing(self) -> Iterator[None]:
        """add.lock: every change of a job's state (add, claim, cancel, retry, clear, update) happens under it."""
        fd = os.open(self.root / "add.lock", os.O_WRONLY | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)  # drops the flock

    def _add(
        self,
        args: list[str],
        cwd: str,
        in_dir: str | None,
        out_dir: str | None,
        kind: str,
        grants: list[str] | None,
        snapshot: str | None,
        label: str | None,
    ) -> Job:
        job_id = self._next_id()
        args = list(args)
        if snapshot is not None:  # written before the job: no runner ever sees the job without it
            self._write_file(self.snapshot_path(job_id), snapshot)
            args.append(str(self.snapshot_path(job_id)))
        job = Job(
            job_id,
            args,
            cwd,
            in_dir,
            out_dir,
            kind=kind,
            grants=list(grants) if grants is not None else None,
            label=label,
        )
        self._write(job)
        self._write_file(self.root / "next_id", str(job.id + 1))
        return job

    def add(
        self,
        args: list[str],
        cwd: str,
        in_dir: str | None,
        out_dir: str | None,
        kind: str = "command",
        grants: list[str] | None = None,
        snapshot: str | None = None,
        label: str | None = None,
    ) -> Job:
        """A new queued job. With `snapshot` (a flow's text), that text is saved as the job's snapshot_path, 0600,
        and its path is appended to args, in the same locked step as the job itself."""
        with self._changing():
            return self._add(args, cwd, in_dir, out_dir, kind, grants, snapshot, label)

    def _get(self, job_id: int) -> Job | None:
        path = self._path(job_id)
        if not path.exists():
            return None
        try:
            return _load(path)
        except (OSError, ValueError, TypeError) as e:
            _warn(path, e)
            return None

    def claim_next(self) -> Job | None:
        """The lowest queued job, marked running in the same locked step (so a cancel cannot slip in between)."""
        with self._changing():
            job = self.next_queued()
            if job is not None:
                job.status, job.started, job.pid = "running", time.time(), None
                self._write(job)
            return job

    def cancel(self, job_id: int) -> Job | None:
        """The job as it was (None when there is none); it is cancelled only when it was queued."""
        with self._changing():
            job = self._get(job_id)
            if job is not None and job.status == "queued":
                self._write(dataclasses.replace(job, status="cancelled", ended=time.time()))
            return job

    def retry(self, job_id: int) -> Job | None:
        """A new queued job like a failed or cancelled one (same args, folders, kind, grants, label; a flow's
        snapshot copied to the new job's own file); else None."""
        with self._changing():
            job = self._get(job_id)
            if job is None or job.status not in ("failed", "cancelled"):
                return None
            args, snapshot = job.args, None
            if args[-1] == str(self.snapshot_path(job.id)):
                args = args[:-1]
                try:
                    snapshot = self.snapshot_path(job.id).read_text(encoding="utf-8")
                except OSError, UnicodeError:
                    snapshot = ""  # gone or unreadable: the new job's empty copy is refused when it is run
            return self._add(
                args, job.cwd, job.in_dir, job.out_dir, job.kind, job.grants, snapshot, job.label
            )

    def clear(self) -> int:
        """Delete done, failed and cancelled jobs, their logs and snapshots; how many."""
        with self._changing():
            gone = [j for j in self.jobs() if j.status in ("done", "failed", "cancelled")]
            for j in gone:
                self._path(j.id).unlink(missing_ok=True)
                self.log_path(j.id).unlink(missing_ok=True)
                self.snapshot_path(j.id).unlink(missing_ok=True)
            return len(gone)

    def jobs(self) -> list[Job]:
        out = []
        for p in sorted(self.jobs_dir.glob("*.json")):
            if _job_id(p) is None:
                continue
            try:
                out.append(_load(p))
            except (OSError, ValueError, TypeError) as e:
                _warn(p, e)
        return out

    def next_queued(self) -> Job | None:
        return next((j for j in self.jobs() if j.status == "queued"), None)

    def update(self, job_id: int, only_if: str | None = None, **fields) -> Job | None:
        """The job with fields set and saved; None (after a warning) when its file cannot be read. With `only_if`, a
        job whose status is another one is returned unchanged."""
        path = self._path(job_id)
        with self._changing():
            try:
                job = _load(path)
            except (OSError, ValueError, TypeError) as e:
                _warn(path, e)
                return None
            if only_if is not None and job.status != only_if:
                return job
            for k, v in fields.items():
                if k not in _FIELDS:
                    raise AttributeError(k)
                setattr(job, k, v)
            self._write(job)
            return job

    def requeue_orphans(self, kill_after: float = KILL_AFTER) -> None:
        """Jobs left `running` by a dead runner go back to `queued`; a child of theirs still alive is stopped first,
        so a job never runs twice at once. Only a process with the saved pid and start time is stopped: after a
        reboot or crash the pid may belong to another process (none saved: never stopped)."""
        for j in self.jobs():
            if j.status == "running":
                if (
                    j.pid is not None
                    and j.pid > 1
                    and j.lstart is not None
                    and _alive(j.pid)
                    and pidstart.fingerprint(j.pid) == j.lstart
                ):
                    _stop(j.pid, kill_after)
                self.update(j.id, status="queued", started=None, pid=None, lstart=None)

    @contextlib.contextmanager
    def lock(self) -> Iterator[None]:
        """The runner lock: an flock on runner.lock held for the runner's whole life (the kernel drops it on any
        death, so a reused pid never blocks the queue); raises LockHeld when another runner has it. The pid in
        the file is only for the message."""
        path = self.root / "runner.lock"
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)  # not inheritable: children never hold it
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                try:
                    pid = int(os.read(fd, 32).decode().strip() or 0)
                except ValueError:
                    pid = 0
                raise LockHeld(pid) from None
            os.ftruncate(fd, 0)
            os.write(fd, str(os.getpid()).encode())
            try:
                yield
            finally:
                with contextlib.suppress(OSError):
                    os.ftruncate(fd, 0)  # never unlinked: a waiting opener would lock a dead inode
        finally:
            os.close(fd)
