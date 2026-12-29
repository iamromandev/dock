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
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

from hostkit import pidstart
from hostkit.flowruns import RunError, Runs, check_name
from hostkit.notice import default_notice

STATUSES = ("queued", "running", "done", "failed", "cancelled")
KILL_AFTER = 5.0  # seconds a left-over child gets after SIGTERM before SIGKILL
MAX_RETRIES = 5
RETRY_GRACE = 600.0  # seconds after a failure with retries left during which its retry is still expected


class UnreadableJob(Exception):
    """A job file a strict read could not load (damaged, or written by a newer dock)."""

    def __init__(self, path: Path, error: Exception):
        super().__init__(f"{path.name}: {error}")
        self.path = path
        self.error = error


class LockHeld(Exception):
    def __init__(self, pid: int, scheduled: bool = False):
        super().__init__(f"already running (pid {pid})")
        self.pid = pid
        self.scheduled = scheduled  # the holder runs scheduled jobs only (`dock schedule check`)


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
    run: str | None = None  # the flow run its child created or resumes, named before the child starts
    resume: bool = False  # run `dock flow resume --yes <run>` instead of `flow run`
    resume_from: int | None = None  # the 1-based step a resumed job restarts at, set at retry
    # how many times a failed run is retried automatically (0..MAX_RETRIES), copied along the chain
    retries: int = 0
    attempt: int = 0  # 0 for an added job, k for the k-th automatic retry
    retry_of: int | None = None  # the first job of a chain of automatic retries
    ahead: bool = False  # runs before other queued jobs (an automatic retry)
    schedule: int | None = None  # the schedule that added it, kept by automatic retries only
    turn: int | None = None  # that schedule's number for it: one job per (schedule, turn)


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


def write_private(path: Path, text: str) -> None:
    """Replace path with text, mode 0600, through a temporary file beside it."""
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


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
    if (
        type(job.retries) is not int
        or type(job.attempt) is not int
        or not 0 <= job.attempt <= job.retries <= MAX_RETRIES
        or (job.retry_of is not None and (type(job.retry_of) is not int or job.retry_of < 1))
        or type(job.ahead) is not bool
    ):
        raise ValueError("bad retry fields")
    if (job.schedule is None) != (job.turn is None) or any(
        v is not None and (type(v) is not int or v < 1) for v in (job.schedule, job.turn)
    ):
        raise ValueError("bad schedule fields")
    if not _run_fields_ok(job):  # the job still loads: it just starts over
        job.run, job.resume, job.resume_from = None, False, None
    return job


def _run_fields_ok(job: Job) -> bool:
    try:
        if job.run is not None:
            check_name(job.run)
    except RunError:
        return False
    if type(job.resume) is not bool or (job.resume and job.run is None):
        return False
    return job.resume_from is None or (type(job.resume_from) is int and job.resume_from >= 0)


def _warn(path: Path, e: Exception) -> None:
    default_notice(f"dock: queue: skipping unreadable job file {path.name}: {type(e).__name__}")


class Queue:
    def __init__(self, home: Path):
        self.root = Path(home) / "queue"
        self.jobs_dir = self.root / "jobs"
        self._unsure: set[int] = set()  # jobs that requeue_orphans already reported as unchecked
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
        write_private(path, text)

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
        run: str | None = None,
        resume_from: int | None = None,
        retries: int = 0,
        attempt: int = 0,
        retry_of: int | None = None,
        ahead: bool = False,
        schedule: int | None = None,
        turn: int | None = None,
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
            run=run,
            resume=resume_from is not None,
            resume_from=resume_from,
            retries=retries,
            attempt=attempt,
            retry_of=retry_of,
            ahead=ahead,
            schedule=schedule,
            turn=turn,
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
        retries: int = 0,
        schedule: int | None = None,
        turn: int | None = None,
        jobs: list[Job] | None = None,
    ) -> Job:
        """A new queued job. With `snapshot` (a flow's text), that text is saved as the job's snapshot_path, 0600,
        and its path is appended to args, in the same locked step as the job itself. `retries` (0..MAX_RETRIES) is
        how often a failed run is retried automatically; ValueError outside it. With `schedule` and `turn`, a job that
        already has that pair is returned and nothing is added; it is looked for in `jobs`, a list already read by a
        caller that lets nobody else add the pair meanwhile, else in `jobs()`."""
        if type(retries) is not int or not 0 <= retries <= MAX_RETRIES:
            raise ValueError(f"retries must be 0 to {MAX_RETRIES}")
        if (schedule is None) != (turn is None):
            raise ValueError("schedule and turn go together")
        with self._changing():
            if schedule is not None:
                for job in self.jobs() if jobs is None else jobs:
                    if (job.schedule, job.turn) == (schedule, turn):
                        return job
            return self._add(
                args,
                cwd,
                in_dir,
                out_dir,
                kind,
                grants,
                snapshot,
                label,
                retries=retries,
                schedule=schedule,
                turn=turn,
            )

    def _get(self, job_id: int) -> Job | None:
        path = self._path(job_id)
        if not path.exists():
            return None
        try:
            return _load(path)
        except (OSError, ValueError, TypeError) as e:
            _warn(path, e)
            return None

    def claim_next(self, scheduled: bool = False) -> Job | None:
        """The next_queued job, marked running in the same locked step (so a cancel cannot slip in between)."""
        with self._changing():
            job = self.next_queued(scheduled)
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

    def set_run(self, job_id: int, name: str) -> None:
        """The run a job's child is about to create under `name`; the job no longer resumes anything. The run it
        had before, if another one, is deleted (best effort, outside the lock) unless another job refers to it.
        OSError when the job cannot be saved: nothing was changed and no child should start."""
        check_name(name)
        with self._changing():
            job = self._get(job_id)
            if job is None:
                raise OSError(f"cannot save job {job_id}")
            old = job.run
            others = {j.run for j in self.jobs() if j.id != job_id}
            self._write(dataclasses.replace(job, run=name, resume=False, resume_from=None))
        if old is not None and old != name and old not in others:
            Runs(self.root.parent).discard(old)

    def retry(
        self,
        job_id: int,
        *,
        fresh: bool = False,
        check: Callable[[Job], tuple[int | None, str | None]] | None = None,
        auto: bool = False,
    ) -> tuple[Job | None, str | None]:
        """A new queued job like a failed or cancelled one (same args, folders, kind, grants, label; a flow's
        snapshot copied to the new job's own file), and why it starts over (None when it does not or no reason is
        worth showing); (None, None) when there is no such job or it is not failed or cancelled.

        A flow job with a kept run resumes it when `check(old job)` gives a step; `fresh`, no `check` or a check that
        gives a reason (or raises) makes the new job start over.

        With `auto` the new job is the next automatic attempt of the job's chain: it runs ahead of the other queued
        jobs, and there is none (None, None) when the job has no retries left. Only such an attempt stays a job of
        its schedule."""
        with self._changing():
            job = self._get(job_id)
        if job is None or job.status not in ("failed", "cancelled") or (auto and job.attempt >= job.retries):
            return None, None
        run, step, why = None, None, None
        if job.kind == "flow" and job.run is not None and not fresh and check is not None:
            try:  # without the lock: a check loads and checks the whole flow
                step, why = check(job)
            except Exception:  # a flow that cannot be loaded, a folder that cannot be read: start over
                step, why = None, "its run cannot be checked"
            run = job.run if step is not None else None
        with self._changing():
            job = self._get(job_id)  # it may have changed while it was checked
            if (
                job is None
                or job.status not in ("failed", "cancelled")
                or (run is not None and job.run != run)
                or (auto and job.attempt >= job.retries)
            ):
                return None, None
            args, snapshot = job.args, None
            if args[-1] == str(self.snapshot_path(job.id)):
                args = args[:-1]
                try:
                    snapshot = self.snapshot_path(job.id).read_text(encoding="utf-8")
                except OSError, UnicodeError:
                    snapshot = ""  # gone or unreadable: the new job's empty copy is refused when it is run
            new = self._add(
                args,
                job.cwd,
                job.in_dir,
                job.out_dir,
                job.kind,
                job.grants,
                snapshot,
                job.label,
                run,
                step,
                retries=job.retries,
                attempt=job.attempt + 1 if auto else 0,
                retry_of=(job.retry_of or job.id) if auto else None,
                ahead=auto,
                schedule=job.schedule if auto else None,
                turn=job.turn if auto else None,
            )
            return new, why

    def _ended(self, job: Job) -> float:
        """When a finished job ended: its `ended`, else its file's last change."""
        if job.ended is not None:
            return job.ended
        try:
            return self._path(job.id).stat().st_mtime
        except OSError:
            return 0.0

    def _runner_active(self) -> bool:
        """Whether a runner holds runner.lock now (probed without waiting; never creates the file)."""
        try:
            fd = os.open(self.root / "runner.lock", os.O_RDONLY | os.O_NOFOLLOW)
        except FileNotFoundError:
            return False
        except OSError:
            return True  # cannot tell: as if one ran
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        except OSError:
            return True
        finally:
            os.close(fd)  # releases a lock the probe took
        return False

    def scheduled_runner(self) -> bool:
        """Whether a runner of scheduled jobs (`lock(scheduled=True)`) has the queue now."""
        if not self._runner_active():
            return False
        try:
            return (self.root / "runner.lock").read_text(errors="replace").split()[1:] == ["schedule"]
        except OSError:
            return False

    def _pending(self, everything: list[Job]) -> set[int]:
        """The retry chains (by first job) with an attempt queued, running or still to be made."""
        pending: set[int] = set()
        latest: dict[int, Job] = {}
        for j in everything:
            chain = j.retry_of or j.id
            if j.status in ("queued", "running"):
                pending.add(chain)
            if chain not in latest or j.attempt >= latest[chain].attempt:
                latest[chain] = j
        runner = None
        for chain, j in latest.items():
            if j.status == "failed" and j.attempt < j.retries:
                # its automatic retry is not made yet: the runner makes it right after the failure. A failure older
                # than RETRY_GRACE with no runner holding the queue was final (a crash, or a dock from before
                # final failures set retries = attempt): it is not waited for
                if runner is None:
                    runner = self._runner_active()
                if runner or time.time() - self._ended(j) < RETRY_GRACE:
                    pending.add(chain)
        return pending

    def unfinished(self, schedule: int, jobs: list[Job] | None = None) -> bool:
        """Whether a job of this schedule, or an automatic retry of it, is queued, running or still to be made.
        `jobs`: a list already read, else `jobs()`."""
        everything = self.jobs() if jobs is None else jobs
        pending = self._pending(everything)
        return any(j.schedule == schedule and (j.retry_of or j.id) in pending for j in everything)

    def _cleanable(self, everything: list[Job], before: float | None) -> list[Job]:
        pending = self._pending(everything)
        return [
            j
            for j in everything
            if j.status in ("done", "failed", "cancelled")
            and (j.retry_of or j.id) not in pending
            and (before is None or self._ended(j) < before)
        ]

    def cleanable(self, before: float | None = None, jobs: list[Job] | None = None) -> list[Job]:
        """The finished jobs `dock clean` may delete: done, failed or cancelled, not in a retry chain with an attempt
        still to come, and (with `before`) ended before that time (`ended`, else the job file's last change). `jobs`:
        a list already read (e.g. strictly), else `jobs()`."""
        return self._cleanable(self.jobs() if jobs is None else jobs, before)

    def _delete(self, everything: list[Job], gone: list[Job]) -> tuple[set[int], set[str]]:
        """Delete these jobs' files (lock held by the caller) and then, outside it, the runs no remaining job refers
        to; (ids deleted, runs that could not be discarded)."""
        for j in gone:
            self._path(j.id).unlink(missing_ok=True)
            self.log_path(j.id).unlink(missing_ok=True)
            self.snapshot_path(j.id).unlink(missing_ok=True)
        kept = {j.run for j in everything if j not in gone}
        return {j.id for j in gone}, {j.run for j in gone if j.run is not None and j.run not in kept}

    def _discard(self, runs: set[str]) -> set[str]:
        """Discard runs outside the queue lock (a deep work folder can take seconds); those that are held or cannot
        be removed."""
        store = Runs(self.root.parent)
        return {name for name in sorted(runs) if not store.discard(name)}

    def remove_finished(self, only: set[int], before: float | None = None) -> tuple[set[int], set[str]]:
        """dock clean: delete, in one locked step, the jobs of `only` that `cleanable(before)` still gives, read
        strictly (UnreadableJob: nothing is deleted); (ids deleted, runs of theirs that were busy and kept)."""
        with self._changing():
            everything = self.jobs(strict=True)
            gone = [j for j in self._cleanable(everything, before) if j.id in only]
            ids, runs = self._delete(everything, gone)
        return ids, self._discard(runs)

    def clear(self, before: float | None = None, only: set[int] | None = None) -> int:
        """Delete done, failed and cancelled jobs, their logs and snapshots, and the flow runs they kept that no
        remaining job refers to (a queued retry may resume one); how many jobs. With `before` or `only` (dock clean)
        just the jobs `cleanable(before)` gives, of those only the ids in `only`; without them every finished job."""
        if before is not None or only is not None:
            with self._changing():
                everything = self.jobs(strict=True)
                gone = [j for j in self._cleanable(everything, before) if only is None or j.id in only]
                ids, runs = self._delete(everything, gone)
            self._discard(runs)
            return len(ids)
        with self._changing():
            everything = self.jobs()
            gone = [j for j in everything if j.status in ("done", "failed", "cancelled")]
            ids, runs = self._delete(everything, gone)
        self._discard(runs)
        return len(ids)

    def jobs(self, strict: bool = False) -> list[Job]:
        """Every job; a file that cannot be read is warned about and skipped, or with `strict` raises
        UnreadableJob (dock clean must not take an unknown job for none)."""
        out = []
        for p in sorted(self.jobs_dir.glob("*.json")):
            if _job_id(p) is None:
                continue
            try:
                out.append(_load(p))
            except (OSError, ValueError, TypeError) as e:
                if strict:
                    raise UnreadableJob(p, e) from e
                _warn(p, e)
        return out

    def next_queued(self, scheduled: bool = False) -> Job | None:
        """The lowest queued job that runs ahead (an automatic retry), else the lowest queued job. With `scheduled`,
        only jobs a schedule added."""
        queued = [j for j in self.jobs() if j.status == "queued" and not (scheduled and j.schedule is None)]
        return next((j for j in queued if j.ahead), queued[0] if queued else None)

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
        reboot or crash the pid may belong to another process (none saved: never stopped). While the saved pid is
        there but its start time cannot be read (`ps` failed), the job stays `running`, with one notice, until a
        later call can check it."""
        for j in self.jobs():
            if j.status == "running":
                if j.pid is not None and j.pid > 1 and j.lstart is not None:
                    ours = pidstart.same(j.pid, j.lstart)
                    if ours is None:
                        if j.id not in self._unsure:
                            self._unsure.add(j.id)
                            default_notice(
                                f"dock: queue: job {j.id} may still be running: process {j.pid} could not be "
                                "checked; left as it is until a running queue can check it"
                            )
                        continue
                    if ours:
                        _stop(j.pid, kill_after)
                # a flow job that had a run resumes it when it still can (checked again as it starts): else the
                # interrupted run would be orphaned by the new one its restart creates
                again = {"resume": True} if j.kind == "flow" and j.run is not None else {}
                self.update(j.id, status="queued", started=None, pid=None, lstart=None, **again)

    @contextlib.contextmanager
    def lock(self, scheduled: bool = False) -> Iterator[None]:
        """The runner lock: an flock on runner.lock held for the runner's whole life (the kernel drops it on any
        death, so a reused pid never blocks the queue); raises LockHeld when another runner has it. The pid in
        the file, and the word `schedule` after it for a `scheduled` runner, are only for the message."""
        path = self.root / "runner.lock"
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)  # not inheritable: children never hold it
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                words = os.read(fd, 32).decode(errors="replace").split()
                try:
                    pid = int(words[0]) if words else 0
                except ValueError:
                    pid = 0
                raise LockHeld(pid, words[1:] == ["schedule"]) from None
            os.ftruncate(fd, 0)
            os.write(fd, f"{os.getpid()}{' schedule' if scheduled else ''}".encode())
            try:
                yield
            finally:
                with contextlib.suppress(OSError):
                    os.ftruncate(fd, 0)  # never unlinked: a waiting opener would lock a dead inode
        finally:
            os.close(fd)
