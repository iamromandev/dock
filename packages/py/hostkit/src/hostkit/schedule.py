"""Saved schedules: one JSON file each under <home>/schedule, and the queue jobs their due times become.

No CLI knowledge here. Reading creates nothing; every time is passed in.
"""

from __future__ import annotations

import contextlib
import dataclasses
import fcntl
import json
import os
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import tzinfo
from pathlib import Path

from hostkit.notice import default_notice
from hostkit.queue import MAX_RETRIES, STATUSES, Job, Queue, write_private
from hostkit.timing import Timing, next_after

CLOCK_SLACK = 86400.0  # a `since` further ahead of now than this was saved while the clock was wrong
MAX_TIME = 1e11  # no saved time is later: keeps the date arithmetic in range


@dataclass
class Schedule:
    id: int
    timing: Timing
    args: list[str]
    cwd: str
    in_dir: str | None
    out_dir: str | None
    kind: str
    grants: list[str] | None
    label: str | None
    retries: int
    created: float
    since: float  # every time up to this one is handled
    turn: int = 0  # number of the last job added
    looked: bool = False  # the agent has opened its folders once (macOS may ask then)
    missed: bool = False  # an --at whose time passed while the agent was off
    last: dict | None = None  # {"kind": "job", "job": 12, "status": "done"} or {"kind": "skipped"}


@dataclass(frozen=True)
class AgentState:
    on: bool = False
    exe: str = ""
    last_check: float | None = None


def _number(path: Path) -> int | None:
    stem = path.stem
    return int(stem) if stem.isascii() and stem.isdigit() and stem == str(int(stem)) else None


def _int(v: object, low: int, high: int) -> bool:
    return type(v) is int and low <= v <= high


def _time(v: object) -> bool:
    return type(v) in (int, float) and 0 <= v <= MAX_TIME  # false for NaN and infinity too


def _strings(v: object) -> bool:
    return isinstance(v, list) and all(isinstance(s, str) for s in v)


def _timing(data: object) -> Timing:
    if not isinstance(data, dict):
        raise ValueError("bad timing")
    kind, minute, days, seconds = (data.get(k) for k in ("kind", "minute", "days", "seconds"))
    if not isinstance(days, list) or not all(_int(d, 0, 6) for d in days):
        raise ValueError("bad days")
    if kind == "every":
        ok = minute is None and not days and _int(seconds, 1, 10**9)
    else:
        ok = kind in ("at", "daily", "weekly") and seconds is None and _int(minute, 0, 24 * 60 - 1)
        ok = ok and bool(days) == (kind == "weekly")
    if not ok:
        raise ValueError("bad timing")
    return Timing(kind, minute, tuple(days), seconds)


def _last_ok(last: object) -> bool:
    if last is None or last == {"kind": "skipped"}:
        return True
    return (
        isinstance(last, dict)
        and last.get("kind") == "job"
        and type(last.get("job")) is int
        and last.get("status") in STATUSES
    )


_FIELDS = {f.name for f in dataclasses.fields(Schedule)}


def _load(path: Path) -> Schedule:
    """The schedule in path; ValueError or TypeError when it is not one. Unknown keys are ignored."""
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("not an object")
    s = Schedule(**{k: v for k, v in data.items() if k in _FIELDS})
    if type(s.id) is not int or s.id != _number(path):
        raise ValueError("id does not match the file name")
    s.timing = _timing(s.timing)
    if not _strings(s.args) or not s.args:
        raise ValueError("args is not a list of strings")
    if not isinstance(s.cwd, str) or s.kind not in ("command", "flow"):
        raise ValueError("bad cwd or kind")
    if not all(v is None or isinstance(v, str) for v in (s.in_dir, s.out_dir, s.label)):
        raise ValueError("bad folder or label")
    if s.grants is not None and not _strings(s.grants):
        raise ValueError("bad grants")
    if not _int(s.retries, 0, MAX_RETRIES) or type(s.turn) is not int or s.turn < 0:
        raise ValueError("bad retries or turn")
    if not _time(s.created) or not _time(s.since):
        raise ValueError("bad time")
    if type(s.looked) is not bool or type(s.missed) is not bool or not _last_ok(s.last):
        raise ValueError("bad state")
    return s


class Schedules:
    def __init__(self, home: Path, tz: tzinfo | None = None):
        """`tz`: the zone clock times are read in (None: the system's local zone)."""
        self.home = Path(home)
        self.root = self.home / "schedule"
        self.tz = tz

    def _path(self, id: int) -> Path:
        return self.root / f"{id}.json"

    def snapshot_path(self, id: int) -> Path:
        """Where a scheduled flow's approved copy is kept."""
        return self.root / f"{id}.flow.toml"

    @contextlib.contextmanager
    def _changing(self) -> Iterator[None]:
        """schedule/lock: every change happens under it. Taken before the queue's add.lock, never while holding it."""
        fd = os.open(self.root / "lock", os.O_WRONLY | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)

    def _save(self, s: Schedule) -> None:
        write_private(self._path(s.id), json.dumps(dataclasses.asdict(s)))

    def _delete(self, id: int) -> None:
        self._path(id).unlink(missing_ok=True)
        self.snapshot_path(id).unlink(missing_ok=True)

    def _get(self, id: int) -> Schedule | None:
        path = self._path(id)
        try:
            return _load(path)
        except FileNotFoundError:
            return None
        except (OSError, ValueError, TypeError) as e:
            default_notice(f"dock: schedule: skipping unreadable schedule file {path.name}: {type(e).__name__}")
            return None

    def agent(self) -> AgentState:
        """What agent.json says; off when it is missing or damaged."""
        return self._read_agent() or AgentState()

    def agent_damaged(self) -> bool:
        """Whether agent.json is there but cannot be read."""
        return self._read_agent() is None

    def _read_agent(self) -> AgentState | None:
        """What agent.json says; off when there is none, None when it cannot be read."""
        try:
            data = json.loads((self.root / "agent.json").read_text(encoding="utf-8"))
        except FileNotFoundError:
            return AgentState()
        except OSError, ValueError:
            return None
        if not isinstance(data, dict):
            return None
        on, exe, last = data.get("on"), data.get("exe"), data.get("last_check")
        if type(on) is not bool or not isinstance(exe, str) or not (last is None or _time(last)):
            return None
        return AgentState(on, exe, last)

    def _save_agent(self, state: AgentState) -> None:
        write_private(self.root / "agent.json", json.dumps(dataclasses.asdict(state)))

    def switch_on(self, q: Queue, exe: str, now: float) -> None:
        """Save the agent as on, run by `exe`. When it was off, the times that passed meanwhile never run (an --at
        among them is marked `missed`), in the same locked step, so no check sees one without the other."""
        self.home.mkdir(parents=True, exist_ok=True)
        self.root.mkdir(mode=0o700, exist_ok=True)
        with self._changing():
            state = self.agent()
            if not state.on:
                self._pass_missed(q, now)
            self._save_agent(dataclasses.replace(state, on=True, exe=exe))

    def _pass_missed(self, q: Queue, now: float) -> None:
        jobs = {(j.schedule, j.turn): j for j in q.jobs()}
        for s in self.all():
            job = jobs.get((s.id, s.turn + 1))
            if job is not None:  # added by a check that was killed before it saved the schedule
                if s.timing.kind == "at":
                    self._delete(s.id)
                    continue
                s.turn, s.since = s.turn + 1, job.created
                s.last = {"kind": "job", "job": job.id, "status": job.status}
            passed = not s.missed and self._due(s) <= now
            if passed:
                s.since, s.missed = now, s.timing.kind == "at"
            if passed or job is not None:
                self._save(s)

    def switch_off(self) -> None:
        if not self.root.is_dir():
            return
        with self._changing():
            self._save_agent(dataclasses.replace(self.agent(), on=False))

    def checked(self, now: float) -> None:
        """Save the time of the last check."""
        if not self.root.is_dir():
            return
        with self._changing():
            self._save_agent(dataclasses.replace(self.agent(), last_check=now))

    def mark_looked(self, id: int) -> None:
        if not self.root.is_dir():
            return
        with self._changing():
            s = self._get(id)
            if s is not None:
                s.looked = True
                self._save(s)

    def _due(self, s: Schedule) -> float:
        return next_after(s.timing, s.since, s.created, self.tz)

    def add(
        self,
        timing: Timing,
        args: list[str],
        cwd: str,
        in_dir: str | None,
        out_dir: str | None,
        *,
        now: float,
        kind: str = "command",
        grants: list[str] | None = None,
        label: str | None = None,
        retries: int = 0,
        snapshot: str | None = None,
    ) -> Schedule:
        """A new schedule, due from `now` on. With `snapshot` (a flow's text), that text is kept as its own copy.
        `retries` (0..MAX_RETRIES) is what its jobs get; ValueError outside it."""
        if not _int(retries, 0, MAX_RETRIES):
            raise ValueError(f"retries must be 0 to {MAX_RETRIES}")
        self.home.mkdir(parents=True, exist_ok=True)
        self.root.mkdir(mode=0o700, exist_ok=True)
        with self._changing():
            try:
                counter = int((self.root / "next_id").read_text().strip())
            except OSError, ValueError:
                counter = 0
            ids = [i for p in self.root.glob("*.json") if (i := _number(p)) is not None]
            id = max(counter, max(ids, default=0) + 1)
            s = Schedule(
                id,
                timing,
                list(args),
                cwd,
                in_dir,
                out_dir,
                kind,
                list(grants) if grants is not None else None,
                label,
                retries,
                created=now,
                since=now,
            )
            if snapshot is not None:  # written before the schedule: no check ever sees one without it
                write_private(self.snapshot_path(id), snapshot)
            write_private(self.root / "next_id", str(id + 1))
            self._save(s)
        return s

    def _ids(self) -> list[int]:
        return sorted(i for p in self.root.glob("*.json") if (i := _number(p)) is not None)

    def all(self) -> list[Schedule]:
        """Every schedule by id; a file that cannot be read is warned about and skipped."""
        return [s for i in self._ids() if (s := self._get(i)) is not None]

    def read(self) -> tuple[list[Schedule], list[int]]:
        """(every schedule by id, the ids whose file cannot be read), without a warning."""
        found, damaged = [], []
        for id in self._ids():
            try:
                found.append(_load(self._path(id)))
            except FileNotFoundError:  # removed meanwhile
                continue
            except OSError, ValueError, TypeError:
                damaged.append(id)
        return found, damaged

    def remove(self, id: int) -> bool:
        """Delete the schedule and its flow copy, readable or not; False when there is none."""
        if not self.root.is_dir():
            return False
        with self._changing():
            found = self._path(id).exists()
            self._delete(id)
            return found

    def enqueue_due(self, q: Queue, now: float) -> list[Job]:
        """Add a job for each schedule due at `now`, by due time then id; nothing unless the agent is on. A schedule
        with an unfinished job skips this turn. A repeat after a kill between adding a job and saving the schedule
        finds that job again by (schedule, turn)."""
        if not self.root.is_dir():
            return []
        added = []
        with self._changing():
            if not self.agent().on:
                return []
            due = []
            for s in self.all():
                if s.since > now + CLOCK_SLACK:
                    s.since = s.created = now  # an `every` grid starts again from the correct time
                    self._save(s)
                if not s.missed and (when := self._due(s)) <= now:
                    due.append((when, s.id, s))
            # read once: only this method adds a schedule's next turn, under this lock, and each schedule comes up
            # once here, so the jobs added below do not matter to the schedules after them
            jobs = q.jobs() if due else []
            for _, _, s in sorted(due, key=lambda d: d[:2]):
                turn = s.turn + 1
                # the pair first: the job of a killed check is itself unfinished and must not count as a skip
                repeat = any((j.schedule, j.turn) == (s.id, turn) for j in jobs)
                if not repeat and q.unfinished(s.id, jobs):
                    s.since, s.last = now, {"kind": "skipped"}
                    self._save(s)
                    continue
                job = q.add(
                    s.args,
                    s.cwd,
                    s.in_dir,
                    s.out_dir,
                    s.kind,
                    s.grants,
                    self._snapshot(s),
                    s.label,
                    s.retries,
                    schedule=s.id,
                    turn=turn,
                    jobs=jobs,
                )
                added.append(job)
                if s.timing.kind == "at":
                    self._delete(s.id)
                else:
                    s.turn, s.since = turn, now
                    s.last = {"kind": "job", "job": job.id, "status": job.status}
                    self._save(s)
        return added

    def _snapshot(self, s: Schedule) -> str | None:
        if s.kind != "flow":
            return None
        try:
            return self.snapshot_path(s.id).read_text(encoding="utf-8")
        except OSError, UnicodeError:
            return ""  # gone or unreadable: the job's empty copy is refused when it is run

    def record_result(self, id: int, job_id: int, status: str) -> None:
        """Keep how a job of the schedule ended; does nothing when the schedule is gone."""
        if not self.root.is_dir():
            return
        with self._changing():
            s = self._get(id)
            if s is not None:
                s.last = {"kind": "job", "job": job_id, "status": status}
                self._save(s)
