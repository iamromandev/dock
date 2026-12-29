"""Jobs sent by a paired machine, kept and run on this one (the peer side of `dock jobs`).

`JobStore` is the per-machine store under <jobs root>/<n>/, a folder OUTSIDE the dock home (`jobs_root`: dock refuses
to mount anything inside it, and each job's in/ and out/ are mounted); the `next` counter lives in the root (job.json 0600, in/, out/, log, flow.toml for a flow
job); every operation takes the caller's fingerprint and treats a job of another sender as not existing. Uploads go to
a part file in the job folder and are moved into place only after the size and sha256 match; folders below in/ and out/
are created and walked with O_NOFOLLOW, one level at a time, so a link can never lead a write out of the job.

`JobRunner` is one thread that runs the queued jobs one at a time as `dock` subprocesses (the argv shape of
`dock queue`), with stdin closed and the output in the job's log. It lives in the detached `dock mesh serve` process.
"""

from __future__ import annotations

import builtins
import contextlib
import errno
import hashlib
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import threading
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Protocol

from hostkit import isolation, pidstart
from hostkit import queue as procs
from hostkit.flowruns import RunError, check_name, new_name
from hostkit.manifest import ManifestError
from hostkit.mesh import identity as ident
from hostkit.mesh import localonly
from hostkit.mesh.wire import MeshError

MAX_INPUT_BYTES = 2 * 1024**3
MAX_FILES = 1000
MAX_REL = 256
MAX_QUEUED_PER_SENDER = 20
MAX_QUEUED = 100
KEEP_SECONDS = 7 * 86400
UPLOAD_STALE = 600  # an "uploading" job untouched this long is deleted
STOP_AFTER = 5.0  # SIGTERM, then SIGKILL this many seconds later
MAX_ARGS = 256
MAX_ARG = 4096
MAX_NEEDS = 32
MAX_GRANTS = 1000
MAX_FLOW = 256 * 1024
MAX_LABEL = 200
LIST_LIMIT = 200
MAX_OUTPUTS = MAX_FILES
MAX_KEPT_BYTES_PER_SENDER = (
    10 * 1024**3
)  # finished jobs one sender may keep; the oldest are deleted for a new job
DISK_RESERVE = 1024**3  # free bytes a new job or upload must leave on the disk
MAX_LOG_BYTES = 64 * 1024**2  # later output of a job is dropped, with a note
LOG_CHUNK = 1 << 20  # bytes of a log one jlog call returns
STATUSES = ("uploading", "queued", "running", "done", "failed", "cancelled")
FINISHED = ("done", "failed", "cancelled")
_HEX64 = re.compile(r"[0-9a-f]{64}")
_NAME = re.compile(r"[1-9][0-9]*")
# a job's first word: "<plugin id>:<command>", the form `store.resolve` takes for a plugin that is named, not guessed
_ARG0 = re.compile(r"([A-Za-z0-9][A-Za-z0-9._-]*):([A-Za-z0-9][A-Za-z0-9._-]{0,63})")
_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
# open failures that say "this is not an output": gone, a link, a folder in the way, not ours to read
_GONE = {errno.ENOENT, errno.ELOOP, errno.ENOTDIR, errno.EISDIR, errno.EACCES, errno.EPERM, errno.ENXIO}


class JobRefused(Exception):
    """A request the store will not take; the text is what the sender is told."""


def check_rel(rel) -> tuple[str, ...]:
    """The segments of a relative POSIX name, or JobRefused("bad path")."""
    bad = JobRefused("bad path")
    if not isinstance(rel, str) or not rel or len(rel) > MAX_REL or rel.startswith("/") or "\\" in rel:
        raise bad
    if any(ord(c) < 32 or ord(c) == 127 for c in rel):
        raise bad
    try:
        rel.encode("utf-8")
    except UnicodeEncodeError:
        raise bad from None
    parts = tuple(rel.split("/"))
    if any(p in ("", ".", "..") for p in parts):
        raise bad
    return parts


def _int(v) -> bool:
    return type(v) is int


def _walk(start_fd: int, parts: Iterable[str], create: bool) -> int:
    """A descriptor of start/parts..., each folder opened relative to its parent's descriptor with O_NOFOLLOW
    (created first when `create`). The start descriptor stays open; the caller closes the result."""
    cur = os.dup(start_fd)
    try:
        for part in parts:
            if create:
                with contextlib.suppress(FileExistsError):
                    os.mkdir(part, 0o700, dir_fd=cur)
            nxt = os.open(part, _DIR, dir_fd=cur)
            os.close(cur)
            cur = nxt
    except BaseException:
        os.close(cur)
        raise
    return cur


class PutFile:
    """One upload in progress: write() the bytes, then commit() (or abort()). Whatever happens the part file is
    gone and the slot is free after commit() or abort()."""

    def __init__(self, store: JobStore, n: int, index: int, spec: dict, jobfd: int, fd: int, part: str):
        self._store, self._n, self._index, self._spec = store, n, index, spec
        self.size: int = spec["size"]
        self._mu = threading.Lock()  # a write in a worker thread finishes before the descriptors are closed
        self._jobfd, self._fd, self._part = jobfd, fd, part
        self._sha = hashlib.sha256()
        self.written = 0
        self._open = True

    def write(self, data: bytes) -> None:
        with self._mu:
            if not self._open:
                raise JobRefused("upload closed")
            self.written += len(data)
            if self.written > self.size:
                raise JobRefused("too big")
            self._sha.update(data)
            view = memoryview(data)
            try:
                while view:
                    view = view[os.write(self._fd, view) :]
            except OSError:
                raise JobRefused("cannot store file") from None

    def commit(self) -> None:
        with self._mu:
            self._commit()

    def _commit(self) -> None:
        if not self._open:
            raise JobRefused("upload closed")
        try:
            if self.written != self._spec["size"]:
                raise JobRefused("size mismatch")
            if self._sha.hexdigest() != self._spec["sha256"]:
                raise JobRefused("hash mismatch")
            os.fsync(self._fd)
            rec = self._store._load(self._n)
            if rec is None or rec["status"] != "uploading":
                raise JobRefused("no such job")
            parts = check_rel(self._spec["rel"])
            root = os.open(self._spec["root"], _DIR, dir_fd=self._jobfd)
            try:
                parent = _walk(root, parts[:-1], create=True)
            finally:
                os.close(root)
            try:
                os.replace(self._part, parts[-1], src_dir_fd=self._jobfd, dst_dir_fd=parent)
                os.fsync(parent)
            finally:
                os.close(parent)
            with self._store._lock:
                self._store._update(self._n, touched=self._store.clock())
        except OSError:
            raise JobRefused("cannot store file") from None
        finally:
            self._close()

    def abort(self) -> None:
        with self._mu:
            self._close()

    def _close(self) -> None:
        if not self._open:
            return
        self._open = False
        with contextlib.suppress(OSError):
            os.close(self._fd)
        with contextlib.suppress(OSError):
            os.unlink(self._part, dir_fd=self._jobfd)
        with contextlib.suppress(OSError):
            os.close(self._jobfd)
        self._store._release((self._n, self._index))


def jobs_root(store, *, create: bool = True) -> Path:
    """The folder that holds this machine's job folders, created 0700: [mesh] jobs_dir, else `<home>-jobs`.

    Dock refuses to mount a folder inside or above the dock home, and a job's in/out folders are mounted, so the root
    must pass the same rules (`isolation.mount_refusal`) and may not be a symlink. MeshError says what is wrong
    (every message names `[mesh] jobs_dir`). With `create=False` the rules are checked and nothing is made."""
    try:
        root = store.jobs_dir()
    except ManifestError as e:
        raise MeshError(str(e)) from None
    reason = isolation.mount_refusal(store, root)
    if reason:
        raise MeshError(
            f"jobs folder {root}: it is {reason}; choose another with [mesh] jobs_dir in config.toml"
        )
    if root.is_symlink():
        raise MeshError(
            f"jobs folder {root} is a symlink; choose a real folder with [mesh] jobs_dir in config.toml"
        )
    base = root
    while not base.exists() and base != base.parent:
        base = base.parent
    if not base.is_dir():
        raise MeshError(
            f"jobs folder {root}: {base} is not a folder; choose another with [mesh] jobs_dir in config.toml"
        )
    if not create:
        return root
    try:
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(root, 0o700)
    except OSError as e:
        raise MeshError(
            f"jobs folder {root}: {e.strerror or e}; choose another with [mesh] jobs_dir in config.toml"
        ) from None
    return root


class LazyJobStore:
    """A JobStore that is opened (its folder made) on first use, so a gateway whose job sharing is off never touches the
    jobs folder, and turning sharing on needs no restart. `opened()` is the real store or raises MeshError (what is
    wrong with the folder); any other attribute opens it too."""

    def __init__(self, open_store: Callable[[], JobStore]):
        self._open, self._real = open_store, None
        self._lock = threading.Lock()

    def opened(self) -> JobStore:
        with self._lock:
            if self._real is None:
                self._real = self._open()
            return self._real

    def __getattr__(self, name: str):
        if name.startswith("_"):
            raise AttributeError(name)
        return getattr(self.opened(), name)


class JobStore:
    """The jobs under `root` (see `jobs_root`; the `next` counter lives there too). `installed()` gives {plugin id:
    version} of what runs here, `barred(ids)` why no job may run one of those plugins now (None: all may).
    `clock` is injectable for tests."""

    def __init__(
        self,
        root,
        *,
        installed: Callable[[], dict[str, str]] | None = None,
        barred: Callable[[set[str]], str | None] | None = None,
        clock: Callable[[], float] = time.time,
        free: Callable[[], int] | None = None,
        reserve: int | None = None,
        create: bool = True,
        forget_run: Callable[[str], object] | None = None,
    ):
        """`forget_run(name)` deletes a flow run that belongs to a job being removed (or starting over); it is called
        after the store lock is released, and what it raises is swallowed."""
        self.root = Path(root)
        self._forget_run = forget_run
        self.unchecked: builtins.list[tuple[int, int]] = []  # (job, pid) that the last recover() left running
        self._doomed: builtins.list[str] = []  # runs of deleted jobs, forgotten by _flush() outside the lock
        self._installed = installed or dict
        self.barred = barred
        self.clock = clock
        self._free = free or (lambda: shutil.disk_usage(self.root).free)
        self._reserve = reserve
        self._lock = threading.RLock()
        self._active: set[tuple[int, int]] = set()  # (job, file index) uploads in progress
        self._flights: dict[int, threading.Lock] = {}  # a job whose outputs are being hashed
        if create:  # `create=False`: only to read (counts), the folder is neither made nor changed
            self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
            os.chmod(self.root, 0o700)

    def installed_now(self) -> dict[str, str]:
        """{plugin id: version} of what runs here at this moment."""
        return self._installed()

    def _check_disk(self, nbytes: int) -> None:
        reserve = DISK_RESERVE if self._reserve is None else self._reserve
        if self._free() < nbytes + reserve:
            raise JobRefused("not enough disk space")

    # records -----------------------------------------------------------------------------------------------------
    def dir(self, n: int) -> Path:
        return self.root / str(n)

    def _load(self, n: int) -> dict | None:
        """The record of job `n`, None when it is missing or not a job. Fields this version added (`run`, `resume`,
        `retries`) may be missing (an older record) or wrong: they then count as absent. Unknown keys are kept."""
        try:
            rec = json.loads((self.dir(n) / "job.json").read_text(encoding="utf-8"))
        except OSError, ValueError:
            return None
        ok = (
            isinstance(rec, dict)
            and rec.get("n") == n
            and isinstance(rec.get("owner"), str)
            and rec.get("status") in STATUSES
            and isinstance(rec.get("files"), list)
            and isinstance(rec.get("args"), list)
            and isinstance(rec.get("baseline"), dict)
        )
        if not ok:
            return None
        try:
            if rec.get("run") is not None:
                check_name(rec["run"])
        except RunError:
            rec["run"] = None
        rec.setdefault("run", None)
        if type(rec.get("resume")) is not bool or (rec["resume"] and rec["run"] is None):
            rec["resume"] = False
        if not _int(rec.get("retries")) or rec["retries"] < 0:
            rec["retries"] = 0
        return rec

    def _save(self, rec: dict) -> None:
        ident.write_atomic(self.dir(rec["n"]) / "job.json", json.dumps(rec).encode("utf-8"), 0o600)

    def _update(self, n: int, **fields) -> dict | None:
        with self._lock:
            rec = self._load(n)
            if rec is not None:
                rec.update(fields)
                self._save(rec)
            return rec

    def _numbers(self) -> builtins.list[int]:
        try:
            names = [e.name for e in os.scandir(self.root) if e.is_dir(follow_symlinks=False)]
        except OSError:
            return []
        return sorted(int(x) for x in names if _NAME.fullmatch(x))

    def _all(self) -> builtins.list[dict]:
        return [r for n in self._numbers() if (r := self._load(n)) is not None]

    def counts(self) -> tuple[int, int]:
        """(queued jobs, running jobs) of every sender, for `dock mesh share jobs status`."""
        recs = self._all()
        return sum(r["status"] == "queued" for r in recs), sum(r["status"] == "running" for r in recs)

    def _owned(self, n, owner: str) -> dict:
        rec = self._load(n) if _int(n) and n > 0 else None
        if rec is None or rec["owner"] != owner:
            raise JobRefused("no such job")
        return rec

    def get(self, n, owner: str) -> dict | None:
        try:
            return self._owned(n, owner)
        except JobRefused:
            return None

    @staticmethod
    def _summary(rec: dict) -> dict:
        keys = ("n", "label", "status", "created", "started", "ended", "exit", "error")
        return {k: rec.get(k) for k in keys}

    def list(self, owner: str) -> builtins.list[dict]:
        mine = [r for r in self._all() if r["owner"] == owner]
        return [self._summary(r) for r in reversed(mine)][:LIST_LIMIT]

    def log_path(self, n, owner: str) -> Path:
        self._owned(n, owner)
        return self.dir(n) / "log"

    def append_log(self, n: int, text: str) -> None:
        fd = os.open(self.dir(n) / "log", os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "ab") as f:
            f.write(text.encode("utf-8", "replace"))

    # admission ---------------------------------------------------------------------------------------------------
    def _admit(self, owner: str, needs: builtins.list, nbytes: int, nfiles: int) -> tuple[int, bool]:
        """(jobs waiting, one running) or JobRefused: the limits and what this machine has installed."""
        if nbytes > MAX_INPUT_BYTES:
            raise JobRefused("too big")
        if nfiles > MAX_FILES:
            raise JobRefused("too many files")
        reason = self.barred({pid for pid, _version in needs}) if self.barred is not None else None
        if reason is not None:
            raise JobRefused(reason)
        have = self._installed()
        for pid, version in needs:
            if pid not in have:
                raise JobRefused(f"missing plugin {pid}")
            if have[pid] != version:
                raise JobRefused(f"plugin {pid} is {have[pid]} here")
        self._check_disk(nbytes)
        self._drop_stale_uploads()
        recs = self._all()
        waiting = [r for r in recs if r["status"] in ("uploading", "queued")]
        if len(waiting) >= MAX_QUEUED or sum(r["owner"] == owner for r in waiting) >= MAX_QUEUED_PER_SENDER:
            raise JobRefused("queue full")
        return sum(r["status"] == "queued" for r in recs), any(r["status"] == "running" for r in recs)

    @staticmethod
    def _needs(needs) -> builtins.list[builtins.list[str]]:
        ok = isinstance(needs, list) and len(needs) <= MAX_NEEDS
        ok = ok and all(
            isinstance(x, list)
            and len(x) == 2
            and all(isinstance(s, str) and 0 < len(s) <= 128 and "\0" not in s for s in x)
            for x in needs
        )
        if not ok:
            raise JobRefused("bad request")
        return [list(x) for x in needs]

    def precheck(self, owner: str, needs, nbytes, nfiles) -> tuple[int, bool]:
        """What jcheck answers: (queued, running), or JobRefused with the reason this machine would not take it."""
        if not (_int(nbytes) and _int(nfiles) and nbytes >= 0 and nfiles >= 0):
            raise JobRefused("bad request")
        with self._lock:
            return self._admit(owner, self._needs(needs), nbytes, nfiles)

    def _validate(self, req: dict) -> dict:
        bad = JobRefused("bad request")
        kind, files, has_in = req.get("kind"), req.get("files"), req.get("has_in")
        if kind not in ("command", "flow") or not isinstance(files, list) or type(has_in) is not bool:
            raise bad
        if len(files) > MAX_FILES:
            raise JobRefused("too many files")
        clean, seen = [], set()
        for f in files:
            if not isinstance(f, dict) or f.get("root") not in ("in", "out"):
                raise bad
            check_rel(f.get("rel"))
            size, digest = f.get("size"), f.get("sha256")
            if not (_int(size) and size >= 0) or not isinstance(digest, str) or not _HEX64.fullmatch(digest):
                raise bad
            if (f["root"], f["rel"]) in seen or (f["root"] == "in" and not has_in):
                raise bad
            seen.add((f["root"], f["rel"]))
            clean.append({"root": f["root"], "rel": f["rel"], "size": size, "sha256": digest})
        needs = self._needs(req.get("needs"))
        args = req.get("args")
        if not isinstance(args, list) or len(args) > MAX_ARGS:
            raise bad
        for a in args:
            if isinstance(a, dict):
                i = a.get("file")
                if set(a) != {"file"} or not _int(i) or not 0 <= i < len(clean):
                    raise bad
            elif not isinstance(a, str) or len(a) > MAX_ARG or "\0" in a:
                raise bad
        label = req.get("label")
        if not isinstance(label, str):
            raise bad
        label = "".join(c for c in label if c.isprintable())[:MAX_LABEL] or "job"
        grants, flow = req.get("grants"), req.get("flow")
        if kind == "command":
            # the first word is "<id>:<command>" of a plugin named in needs (installed at that version), the form dock
            # resolves exactly: never another dock command, never an option that would redirect --in/--out
            word = _ARG0.fullmatch(args[0]) if args and isinstance(args[0], str) else None
            if word is None or word[1] not in {p for p, _ in needs}:
                raise bad
            grants = flow = None
        else:
            if (
                not isinstance(flow, str)
                or not flow
                or len(flow.encode("utf-8", "replace")) > MAX_FLOW
                or "\0" in flow
            ):
                raise bad
            if not (
                isinstance(grants, list)
                and len(grants) <= MAX_GRANTS
                and all(isinstance(g, str) and len(g) <= 512 for g in grants)
            ):
                raise bad
            if any(
                not isinstance(a, str) or a.startswith("-") for a in args
            ):  # parameters only, never options
                raise bad
        return {
            "label": label,
            "kind": kind,
            "args": args,
            "files": clean,
            "needs": needs,
            "grants": grants,
            "flow": flow,
            "has_in": has_in,
        }

    def create(self, owner: str, req) -> int:
        """A new job (uploading) for `owner`; its number. JobRefused with the reason otherwise."""
        if not isinstance(req, dict):
            raise JobRefused("bad request")
        spec = self._validate(req)
        with self._lock:
            nbytes = sum(f["size"] for f in spec["files"])
            self._admit(owner, spec["needs"], nbytes, len(spec["files"]))
            self._make_room(owner, nbytes)
            # job numbers have gaps (other senders' jobs, removed ones): intended, a sender learns only that much
            n = self._next_n()
            d = self.dir(n)
            os.mkdir(d, 0o700)
            for sub in ("in", "out"):
                os.mkdir(d / sub, 0o700)
            flow = spec.pop("flow")
            if flow is not None:
                ident.write_atomic(d / "flow.toml", flow.encode("utf-8"), 0o600)
            now = self.clock()
            rec = {
                "n": n,
                "owner": owner,
                **spec,
                "status": "uploading",
                "created": now,
                "touched": now,
                "started": None,
                "ended": None,
                "exit": None,
                "error": None,
                "pid": None,
                "lstart": None,
                "baseline": {},
                "cancel": False,
                "outs": None,
                "run": None,  # the flow run this job's child creates (named by the runner, never by the sender)
                "resume": False,
                "retries": 0,
            }
            self._save(rec)
            ident.write_atomic(self.root / "next", str(n + 1).encode(), 0o600)
        self._flush()
        return n

    def usage(self, n: int) -> int:
        """Bytes under job `n`'s folder (links counted as links, never followed)."""
        total = 0
        for dirpath, dirs, names in os.walk(self.dir(n), followlinks=False):
            for name in [*dirs, *names]:
                with contextlib.suppress(OSError):
                    total += os.lstat(os.path.join(dirpath, name)).st_size
        return total

    def _make_room(self, owner: str, incoming: int) -> None:
        """Keep the sender's finished jobs plus the new one within MAX_KEPT_BYTES_PER_SENDER: delete the oldest
        finished jobs of this sender first (never another sender's, never one that is waiting or running)."""
        finished = sorted(
            (r for r in self._all() if r["owner"] == owner and r["status"] in FINISHED),
            key=lambda r: (r["ended"] or r["created"], r["n"]),
        )
        sizes = {r["n"]: self.usage(r["n"]) for r in finished}
        total = sum(sizes.values())
        for r in finished:
            if total + incoming <= MAX_KEPT_BYTES_PER_SENDER:
                break
            self._drop(r)
            total -= sizes[r["n"]]

    def _drop(self, rec: dict) -> None:
        """Delete a job's folder; the flow run it kept is queued to be forgotten by `_flush`. Lock held."""
        shutil.rmtree(self.dir(rec["n"]), ignore_errors=True)
        if rec.get("run") is not None:
            self._doomed.append(rec["run"])

    def _flush(self) -> None:
        """Forget the flow runs of deleted jobs, outside the lock (a deep work folder takes seconds to delete). A
        failure is the run's own business: it never reaches the caller."""
        with self._lock:
            names, self._doomed = self._doomed, []
        if self._forget_run is None:
            return
        for name in names:
            with contextlib.suppress(Exception):
                self._forget_run(name)

    def _stale_upload(self, rec: dict, now: float, busy: set[int]) -> bool:
        return (
            rec["status"] == "uploading"
            and now - rec.get("touched", rec["created"]) > UPLOAD_STALE
            and rec["n"] not in busy
        )

    def _drop_stale_uploads(self) -> None:
        """Delete the uploads nobody has touched for UPLOAD_STALE (not one being written): an aborted upload must not
        hold a queue place until the hourly sweep. Called with the lock held."""
        now = self.clock()
        busy = {k[0] for k in self._active}
        for rec in self._all():
            if self._stale_upload(rec, now, busy):
                shutil.rmtree(self.dir(rec["n"]), ignore_errors=True)

    def _next_n(self) -> int:
        try:
            counter = int((self.root / "next").read_text().strip())
        except OSError, ValueError:
            counter = 1
        return max(counter, max(self._numbers(), default=0) + 1)

    # uploads -----------------------------------------------------------------------------------------------------
    def _release(self, key: tuple[int, int]) -> None:
        with self._lock:
            self._active.discard(key)

    def open_put(self, n, owner: str, index) -> PutFile:
        with self._lock:
            rec = self._owned(n, owner)
            if rec["status"] != "uploading":
                raise JobRefused("not uploading")
            if not _int(index) or not 0 <= index < len(rec["files"]):
                raise JobRefused("bad request")
            if (n, index) in self._active:
                raise JobRefused("busy")
            self._check_disk(rec["files"][index]["size"])
            self._active.add((n, index))
        part = f".part-{index}"
        jobfd = None
        try:
            jobfd = os.open(self.dir(n), _DIR)
            with contextlib.suppress(FileNotFoundError):
                os.unlink(part, dir_fd=jobfd)
            fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=jobfd)
        except OSError:
            if jobfd is not None:
                os.close(jobfd)
            self._release((n, index))
            raise JobRefused("cannot store file") from None
        return PutFile(self, n, index, rec["files"][index], jobfd, fd, part)

    def put(self, n, owner: str, index, chunks: Iterable[bytes]) -> None:
        pf = self.open_put(n, owner, index)
        try:
            for chunk in chunks:
                pf.write(chunk)
            pf.commit()
        finally:
            pf.abort()

    def _present(self, rec: dict) -> bool:
        try:
            jobfd = os.open(self.dir(rec["n"]), _DIR)
        except OSError:
            return False
        try:
            for f in rec["files"]:
                parts = check_rel(f["rel"])
                root = os.open(f["root"], _DIR, dir_fd=jobfd)
                try:
                    parent = _walk(root, parts[:-1], create=False)
                finally:
                    os.close(root)
                try:
                    st = os.stat(parts[-1], dir_fd=parent, follow_symlinks=False)
                finally:
                    os.close(parent)
                if not stat.S_ISREG(st.st_mode) or st.st_size != f["size"]:
                    return False
        except OSError, JobRefused:
            return False
        finally:
            os.close(jobfd)
        return True

    def start(self, n, owner: str) -> None:
        """uploading -> queued once every file is in place; the out/ folder's content then is the baseline."""
        with self._lock:
            rec = self._owned(n, owner)
            if rec["status"] == "queued":
                return
            if rec["status"] != "uploading":
                raise JobRefused("not uploading")
            if not self._present(rec):
                raise JobRefused("missing files")
            self._update(n, status="queued", baseline=self._scan(n), touched=self.clock())

    def _scan(self, n: int) -> dict[str, builtins.list[int]]:
        """Regular files under out/ (links are neither followed nor listed): {rel: [size, mtime_ns]}."""
        found: dict[str, list[int]] = {}
        out = str(self.dir(n) / "out")
        for dirpath, _dirs, names in os.walk(out, followlinks=False):
            for name in names:
                full = os.path.join(dirpath, name)
                try:
                    st = os.lstat(full)
                except OSError:
                    continue
                if stat.S_ISREG(st.st_mode):
                    found[os.path.relpath(full, out)] = [st.st_size, st.st_mtime_ns]
        return found

    # running -----------------------------------------------------------------------------------------------------
    def claim_next(self) -> dict | None:
        """The oldest queued job, marked running in the same step (a cancel cannot slip in between)."""
        with self._lock:
            for rec in self._all():
                if rec["status"] == "queued":
                    return self._update(
                        rec["n"], status="running", started=self.clock(), pid=None, lstart=None
                    )
        return None

    def cancel_requested(self, n: int) -> bool:
        """True when job `n` was asked to cancel (or is gone): a job claimed a moment ago must then not start."""
        rec = self._load(n)
        return rec is None or bool(rec["cancel"])

    def set_pid(self, n: int, pid: int, lstart: str | None) -> None:
        self._update(n, pid=pid, lstart=lstart)

    def _finish(self, rec: dict, code: int | None, error: str | None) -> None:
        if rec["cancel"]:
            fields = {"status": "cancelled", "error": None}
        elif code == 0 and not error:
            fields = {"status": "done", "error": None}
        else:
            fields = {"status": "failed", "error": error or f"exit {code}"}
        self._update(rec["n"], ended=self.clock(), exit=code, pid=None, lstart=None, **fields)

    def finish(self, n: int, code: int | None, error: str | None) -> None:
        """Record how a running job ended; a job that is not running is left alone."""
        with self._lock:
            rec = self._load(n)
            if rec is not None and rec["status"] == "running":
                self._finish(rec, code, error)

    def cancel(self, n, owner: str) -> str:
        """The job's status after: queued and uploading jobs are cancelled; a running one keeps running until the
        runner has stopped it (its status then becomes cancelled); a finished one is unchanged."""
        with self._lock:
            rec = self._owned(n, owner)
            if rec["status"] in ("uploading", "queued"):
                self._update(n, status="cancelled", ended=self.clock())
                return "cancelled"
            if rec["status"] == "running":
                self._update(n, cancel=True)
            return rec["status"]

    def remove(self, n, owner: str) -> None:
        with self._lock:
            rec = self._owned(n, owner)
            if rec["status"] == "running":
                raise JobRefused("running")
            self._drop(rec)
        self._flush()

    def set_run(self, n: int, name: str) -> None:
        """Record the flow run job `n`'s child is about to create under `name` (the job no longer resumes anything).
        The run it had before, if another, is forgotten after the lock is released. RunError for a bad name, OSError
        when the job cannot be saved: nothing was changed and no child should start."""
        check_name(name)
        with self._lock:
            rec = self._load(n)
            if rec is None:
                raise OSError(f"cannot save job {n}")
            old = rec["run"]
            rec.update(run=name, resume=False)
            self._save(rec)
            if old is not None and old != name:
                self._doomed.append(old)
        self._flush()

    def retry(self, n, owner: str, fresh: bool) -> str:
        """Queue a failed or cancelled job of `owner` again, as the same job: "resume" (a flow with a kept run, unless
        `fresh`), "fresh" (a flow that starts over) or "command". JobRefused "no such job" for a job that is not the
        caller's (or whose folder is gone), "job is <status>" unless it is failed or cancelled, "queue full" over the
        same limits a new job is held to. What it wrote before stays an output; outputs are worked out again."""
        with self._lock:
            rec = self._owned(n, owner)
            if rec["status"] not in ("failed", "cancelled"):
                raise JobRefused(f"job is {rec['status']}")
            if rec["started"] is None and not self._present(rec):  # cancelled before its files had arrived
                raise JobRefused("missing files")
            waiting = [r for r in self._all() if r["status"] in ("uploading", "queued")]
            if (
                len(waiting) >= MAX_QUEUED
                or sum(r["owner"] == owner for r in waiting) >= MAX_QUEUED_PER_SENDER
            ):
                raise JobRefused("queue full")
            if rec["kind"] != "flow":
                mode = "command"
            else:
                mode = "resume" if not fresh and rec["run"] is not None else "fresh"
            self.append_log(n, f"== retry ({mode})\n")
            # a job that never started has no baseline yet: what its uploads put in out/ is not its output
            fresh_baseline = {"baseline": self._scan(n)} if rec["started"] is None else {}
            self._update(
                n, **fresh_baseline, status="queued", started=None, ended=None, exit=None, error=None, pid=None, lstart=None,
                cancel=False, outs=None, resume=mode == "resume", retries=rec["retries"] + 1,
                touched=self.clock(),
            )  # fmt: skip
            return mode

    # outputs -----------------------------------------------------------------------------------------------------
    def _open_out(self, n: int, parts: tuple[str, ...]) -> int:
        """A read-only descriptor of out/<parts>, opened below the folder with O_NOFOLLOW at every step."""
        jobfd = os.open(self.dir(n), _DIR)
        try:
            root = os.open("out", _DIR, dir_fd=jobfd)
            try:
                parent = _walk(root, parts[:-1], create=False)
            finally:
                os.close(root)
            try:
                return os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
            finally:
                os.close(parent)
        finally:
            os.close(jobfd)

    def _hash_out(self, n: int, parts: tuple[str, ...]) -> tuple[int, str] | None:
        """(size, sha256) of out/<parts>; None if it is not a regular file any more."""
        fd = self._open_out(n, parts)
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                return None
            digest = hashlib.sha256()
            while chunk := os.read(fd, 1 << 20):
                digest.update(chunk)
            return st.st_size, digest.hexdigest()
        finally:
            os.close(fd)

    def open_output(self, n, owner: str, index) -> tuple[int, int]:
        """(descriptor, size) of output `index` of `outputs(n, owner)`, to be closed by the caller. JobRefused when
        the job is not finished, the index is wrong, or the file is gone, is not a regular file (a link planted
        since) or changed size since it was hashed."""
        outs = self.outputs(n, owner)
        if not _int(index) or not 0 <= index < len(outs):
            raise JobRefused("bad request")
        want = outs[index]
        try:
            fd = self._open_out(n, check_rel(want["rel"]))
        except OSError:
            raise JobRefused("not available") from None
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size != want["size"]:
            os.close(fd)
            raise JobRefused("not available")
        return fd, st.st_size

    def outputs(self, n, owner: str) -> builtins.list[dict]:
        """[{rel, size, sha256}] of the regular files under out/ that are new or differ in size or mtime from what
        the job started with (at most MAX_OUTPUTS); worked out once, after the job has finished, and kept in its
        record. The hashing runs outside the store lock: a big output must not stop every other job operation."""
        with self._lock:
            rec = self._owned(n, owner)
            if rec["status"] not in ("done", "failed"):
                raise JobRefused("not finished")
            if rec.get("outs") is not None:
                return rec["outs"]
        return self._work_out(n)

    def warm_outputs(self, n: int) -> None:
        """Work out the outputs of a job that has just finished (the runner calls this, outside any lock), so the
        sender's first jouts is answered from the record."""
        with self._lock:
            rec = self._load(n)
            if rec is None or rec["status"] not in ("done", "failed") or rec.get("outs") is not None:
                return
        self._work_out(n)

    def _work_out(self, n: int) -> builtins.list[dict]:
        """The outputs of finished job `n`, hashed by one caller at a time per job: the others wait and use its result."""
        with self._lock:
            flight = self._flights.setdefault(n, threading.Lock())
        with flight:
            try:
                return self._hash_outs(n)
            finally:
                with self._lock:
                    self._flights.pop(n, None)

    def _hash_outs(self, n: int) -> builtins.list[dict]:
        with self._lock:
            rec = self._load(n)
            if rec is None:
                raise JobRefused("no such job")
            if rec.get("outs") is not None:
                return rec["outs"]
            attempt = rec["retries"]  # a retry that lands while this hashes starts a new attempt
        outs = []
        for rel, meta in sorted(self._scan(n).items()):
            if len(outs) >= MAX_OUTPUTS:
                break
            if rec["baseline"].get(rel) == meta:
                continue
            try:
                parts = check_rel(rel)
                got = self._hash_out(n, parts)
            except JobRefused:
                continue
            except OSError as e:
                if e.errno not in _GONE:
                    raise JobRefused(
                        "busy"
                    ) from None  # a passing failure (too many files open, ...): not kept
                continue
            if got is not None:
                outs.append({"rel": rel, "size": got[0], "sha256": got[1]})
        with self._lock:
            now = self._load(n)
            if now is None:
                raise JobRefused("no such job")
            if now["retries"] == attempt and now["status"] in ("done", "failed"):
                self._update(n, outs=outs)  # else the list is for an attempt that is over: not kept
        return outs

    # retention and recovery --------------------------------------------------------------------------------------
    def recover(self) -> builtins.list[int]:
        """After a restart: running jobs are failed as "interrupted" (a leftover child is stopped first, only when
        the pid still has the start time saved). Queued jobs stay queued. The numbers recovered. A job whose child is
        there but cannot be checked (`ps` failed) stays running: see `unchecked`."""
        done, self.unchecked = [], []
        with self._lock:
            for rec in self._all():
                if rec["status"] != "running":
                    continue
                pid, lstart = rec["pid"], rec["lstart"]
                if _int(pid) and pid > 1 and isinstance(lstart, str):
                    ours = pidstart.same(pid, lstart)
                    if ours is None or (ours and not stop_group(pid, STOP_AFTER, lstart)):
                        self.unchecked.append((rec["n"], pid))
                        continue
                self._finish(rec, None, "interrupted")
                done.append(rec["n"])
        return done

    def sweep(self, now: float | None = None) -> int:
        """Delete finished jobs older than KEEP_SECONDS and uploads untouched for UPLOAD_STALE (not one being
        written); how many."""
        now = self.clock() if now is None else now
        removed = 0
        with self._lock:
            busy = {k[0] for k in self._active}
            for n in self._numbers():
                rec = self._load(n)
                if rec is None:
                    try:
                        age = now - self.dir(n).stat().st_mtime
                    except OSError:
                        continue
                    stale = age > UPLOAD_STALE and n not in busy
                elif rec["status"] in FINISHED:
                    stale = now - (rec["ended"] or rec["created"]) > KEEP_SECONDS
                elif rec["status"] == "uploading":
                    stale = self._stale_upload(rec, now, busy)
                else:
                    stale = False
                if stale:
                    if rec is not None:
                        self._drop(rec)
                    else:
                        shutil.rmtree(self.dir(n), ignore_errors=True)
                    removed += 1
        self._flush()
        return removed


# running -----------------------------------------------------------------------------------------------------------
def _group_alive(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
    except (
        ProcessLookupError,
        PermissionError,
    ):  # gone (macOS: a group of only zombies, or not ours, says denied)
        return False
    return True


def stop_group(pid: int, grace: float, lstart: str | None = None) -> bool:
    """Stop the job process `pid` and everything it started: SIGTERM to its process group (a job's child is its own
    session leader, so its group is its pid), SIGKILL to what is left after `grace` seconds. With `lstart`, a pid that
    is alive with another start time was reused by some other program: nothing is signalled. False when the job may
    still be running because its process could not be checked (`ps` failed)."""
    if pid <= 1 or pid == os.getpgrp():
        return True

    def ours() -> bool | None:
        # a gone leader leaves its group (pinned by the members) as the only thing that can be ours
        return True if lstart is None or not procs._alive(pid) else pidstart.same(pid, lstart)

    if not (mine := ours()):
        return mine is False
    try:
        os.killpg(pid, signal.SIGTERM)
    except ProcessLookupError, PermissionError:
        return True
    deadline = time.monotonic() + grace
    while _group_alive(pid) and time.monotonic() < deadline:
        time.sleep(0.05)
    if not _group_alive(pid):
        return True
    if mine := ours():
        with contextlib.suppress(OSError):
            os.killpg(pid, signal.SIGKILL)
    return mine is not None


class Spawn(Protocol):
    """Runs `argv` in `cwd`, output to `log`; its exit code. `env_extra` is added to the environment."""

    def __call__(
        self,
        argv: list[str],
        cwd: str,
        log: Path,
        on_start: Callable[[int, str | None], None],
        env_extra: dict[str, str] | None = None,
    ) -> int: ...


# (flow path, its parameter args, in folder, out folder, run name) -> (step to run first, None) or (None, reason)
RunCheck = Callable[[str, "list[str]", str, str, str], "tuple[int | None, str | None]"]


def _pump(src: int, fd: int) -> None:
    """Copy the child's output (descriptor `src`) to the log `fd` up to MAX_LOG_BYTES in all, then say so once and
    go on reading, so the child never blocks on a full pipe; closes both ends."""
    try:
        written = os.fstat(fd).st_size
        noted = False
        while chunk := os.read(src, 65536):
            room = MAX_LOG_BYTES - written
            if room > 0:
                os.write(fd, chunk[:room])
                written += min(room, len(chunk))
            if len(chunk) > max(room, 0) and not noted:
                noted = True
                os.write(fd, f"\ndock: log truncated at {MAX_LOG_BYTES} bytes\n".encode())
    except OSError:
        pass
    finally:
        os.close(src)
        os.close(fd)


def subprocess_spawn(
    argv: list[str],
    cwd: str,
    log: Path,
    on_start: Callable[[int, str | None], None],
    env_extra: dict[str, str] | None = None,
) -> int:
    """Run argv with stdin closed, stdout and stderr appended to `log` (at most MAX_LOG_BYTES), no terminal; its
    exit code. `env_extra` is added to the environment."""
    fd = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
    try:
        env = {k: v for k, v in os.environ.items() if k != "TERM"}
        env["NO_COLOR"] = "1"
        env.update(env_extra or {})
        proc = subprocess.Popen(
            argv,
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            env=env,
            close_fds=True,
            start_new_session=True,
        )
    except BaseException:
        os.close(fd)
        raise
    assert proc.stdout is not None
    pump = threading.Thread(
        target=_pump, args=(os.dup(proc.stdout.fileno()), fd), daemon=True, name="mesh-jobs-log"
    )
    proc.stdout.close()
    pump.start()
    try:
        on_start(proc.pid, pidstart.fingerprint(proc.pid))
    except BaseException:
        with contextlib.suppress(OSError):
            os.killpg(proc.pid, signal.SIGKILL)
        proc.wait()
        raise
    code = proc.wait()
    pump.join(2.0)  # a grandchild that outlives the job may hold the pipe: the log is closed when it lets go
    return code


class JobRunner:
    """Runs queued jobs one at a time on its own thread. `grants_for(path)` gives the grants summary of the flow
    snapshot at `path` as this machine computes it (a flow job runs only when it equals what the sender approved);
    `steps_of(path)` the plugins its steps run (none may be barred, see `JobStore`).
    `sharing()` says whether job sharing is on (jobs stay queued while it is off); `is_paired(fp)` whether the
    sender is still a paired machine (a job of one that is not fails instead of running)."""

    def __init__(
        self,
        jobs: JobStore,
        exe: str,
        *,
        spawn: Spawn = subprocess_spawn,
        grants_for: Callable[[str], list[str]] | None = None,
        steps_of: Callable[[str], set[str]] | None = None,
        sharing: Callable[[], bool] | None = None,
        is_paired: Callable[[str], bool] | None = None,
        run_check: RunCheck | None = None,
        emit: Callable[[str], None] | None = None,
        sweep_every: float = 3600.0,
        poll: float = 30.0,
    ):
        self.jobs, self.exe, self.spawn, self.grants_for = jobs, exe, spawn, grants_for
        self.sharing, self.is_paired, self.run_check = sharing, is_paired, run_check
        self.steps_of = steps_of
        self.emit = emit or (lambda _l: None)
        self.sweep_every, self.poll = sweep_every, poll
        self._wake = threading.Event()
        self._halt = threading.Event()
        self._lock = threading.Lock()
        self._current: int | None = None
        self._pid: int | None = None
        self._lstart: str | None = None
        self._cancel = False
        self._recovered = False
        self._unsure: set[int] = set()  # jobs already reported as unchecked
        self._thread: threading.Thread | None = None

    # control -----------------------------------------------------------------------------------------------------
    def _recover(self) -> None:
        for n in self.jobs.recover():
            self.emit(f"mesh: job {n} was interrupted by a restart")
        left = self.jobs.unchecked
        for n, pid in left:
            if n not in self._unsure:
                self._unsure.add(n)
                self.emit(f"mesh: job {n} may still be running: process {pid} could not be checked; trying again")
        self._recovered = not left  # else the loop tries again (never while a job of its own runs)

    def start(self) -> None:
        if (
            self._sharing_on()
        ):  # with sharing off the jobs folder is not touched: the loop recovers once it is on
            try:
                self._recover()
            except Exception as e:  # a bad folder: the loop tries again and says so
                self.emit(f"mesh: jobs: cannot use the job store: {type(e).__name__}: {str(e)[:200]}")
        self._thread = threading.Thread(target=self._loop, daemon=True, name="mesh-jobs")
        self._thread.start()

    def wake(self) -> None:
        self._wake.set()

    def stop(self) -> None:
        """Stop the running job (it ends as failed, "interrupted") and the thread."""
        self._halt.set()
        self._wake.set()
        self._signal_current()
        if self._thread is not None:
            self._thread.join(STOP_AFTER + 5)

    def cancel(self, n: int) -> bool:
        """Stop job `n` when it is the one running; False when it is not."""
        with self._lock:
            if self._current != n:
                return False
            self._cancel = True
        self._signal_current()
        return True

    def _signal_current(self) -> None:
        with self._lock:
            pid, lstart = self._pid, self._lstart
        if pid is not None:
            threading.Thread(
                target=stop_group, args=(pid, STOP_AFTER, lstart), daemon=True, name="mesh-jobs-stop"
            ).start()

    # the loop ----------------------------------------------------------------------------------------------------
    def _sharing_on(self) -> bool:
        if self.sharing is None:
            return True
        try:
            return bool(self.sharing())
        except Exception:  # a settings file that cannot be read is "off", as for every request
            return False

    def _loop(self) -> None:
        last_sweep = float("-inf")
        said = ""  # the last store problem reported: said again only when it changes
        while not self._halt.is_set():
            rec = None
            if self._sharing_on():
                try:
                    if not self._recovered:
                        self._recover()
                    if time.monotonic() - last_sweep >= self.sweep_every:
                        last_sweep = time.monotonic()
                        with contextlib.suppress(Exception):
                            self.jobs.sweep()
                    rec = self.jobs.claim_next()
                    said = ""
                except Exception as e:  # a store that cannot be opened or read: try again later
                    line = f"mesh: jobs: cannot use the job store: {type(e).__name__}: {str(e)[:200]}"
                    if line != said:
                        said = line
                        self.emit(line)
            if rec is None:
                self._wake.wait(self.poll)
                self._wake.clear()
                continue
            self._run_one(rec)

    def _argv(self, rec: dict) -> tuple[list[str], dict[str, str]]:
        """(argv, extra environment) of a claimed job. The environment always says that a paired machine sent the job
        (see `localonly`), and nothing in it comes from the sender. A flow job names its run before its child starts (the child
        creates it under that name, so the job always knows which run to resume): a retried one resumes the run it
        kept when `run_check` says it still can, else it starts over (the old run is forgotten) and says why in the
        log. The run name comes only from this machine's own record. OSError when the name cannot be stored."""
        n = rec["n"]
        env = {localonly.PEER_JOB_ENV: "1"}
        d = self.jobs.dir(n)
        paths = [str(d / f["root"] / f["rel"]) for f in rec["files"]]
        args = [paths[a["file"]] if isinstance(a, dict) else a for a in rec["args"]]
        in_dir = str(d / ("in" if rec["has_in"] else "out"))
        base = [self.exe, "--in", in_dir, "--out", str(d / "out")]
        if rec["kind"] != "flow":
            return [*base, *args], env
        flow = str(d / "flow.toml")
        if rec.get("resume") and rec.get("run") is not None:
            step, why = self._check_run(flow, args, in_dir, str(d / "out"), rec["run"])
            if step is not None:
                return [self.exe, "flow", "resume", "--yes", rec["run"]], env
            self.jobs.append_log(n, f"starting over: {why}\n")
        name = new_name()
        self.jobs.set_run(n, name)
        return [*base, "flow", "run", flow, "--yes", *args], {**env, "DOCK_RUN_NAME": name}

    def _check_run(
        self, flow: str, args: list[str], in_dir: str, out_dir: str, run: str
    ) -> tuple[int | None, str]:
        if self.run_check is None:
            return None, "this machine cannot check runs"
        try:
            step, why = self.run_check(flow, args, in_dir, out_dir, run)
        except Exception:
            return None, "the flow cannot be checked here"
        return (step, "") if step is not None else (None, why or "its run cannot be resumed")

    def _recheck(self, rec: dict) -> str | None:
        """Why a flow job must not run: its grants here are not the ones that were approved."""
        if self.grants_for is None:
            return "this machine cannot check flow grants"
        try:
            now = self.grants_for(str(self.jobs.dir(rec["n"]) / "flow.toml"))
        except Exception as e:
            return f"the flow cannot be checked here: {type(e).__name__}: {str(e)[:150]}"
        if now != rec["grants"]:
            added = sorted(set(now) - set(rec["grants"] or []))
            gone = sorted(set(rec["grants"] or []) - set(now))
            parts = [
                f"now also {', '.join(added)}" if added else "",
                f"no longer {', '.join(gone)}" if gone else "",
            ]
            return ("grants differ: " + "; ".join(p for p in parts if p))[:300]
        return None

    def _barred(self, rec: dict) -> str | None:
        """Why a job must not run: a plugin it runs is one no job may run here. The sender wrote `needs`, so what the
        job really runs is looked at too: the command's plugin, or the plugin of every step of the flow."""
        if self.jobs.barred is None:
            return None
        used = {pid for pid, _version in rec["needs"]}
        if rec["kind"] != "flow":
            used.add(rec["args"][0].partition(":")[0])
        elif self.steps_of is None:
            return "this machine cannot check the flow's steps"
        else:
            try:
                used |= self.steps_of(str(self.jobs.dir(rec["n"]) / "flow.toml"))
            except Exception as e:
                return f"the flow cannot be checked here: {type(e).__name__}: {str(e)[:150]}"
        return self.jobs.barred(used)

    def _refusal(self, rec: dict) -> str | None:
        """Why a claimed job must not run any more: what was true when it was accepted is not true now."""
        if self.is_paired is not None:
            try:
                paired = self.is_paired(rec["owner"])
            except Exception:
                return "the sender cannot be checked here"
            if not paired:
                return "sender is no longer paired"
        reason = self._barred(rec)
        if reason is not None:
            return reason
        have = self.jobs.installed_now()
        for pid, version in rec["needs"]:
            if pid not in have:
                return f"plugin {pid} was removed"
            if have[pid] != version:
                return f"plugin {pid} is now {have[pid]}"
        return self._recheck(rec) if rec["kind"] == "flow" else None

    def _run_one(self, rec: dict) -> None:
        n = rec["n"]
        with self._lock:
            self._current, self._pid, self._lstart, self._cancel = n, None, None, False
        error, code = None, None
        try:
            if self.jobs.cancel_requested(n):
                pass  # cancelled between the claim and now: it must not start (it ends as cancelled)
            else:
                reason = self._refusal(rec)
                if reason is not None:
                    self.jobs.append_log(n, f"dock: {reason}\n")
                    error, code = reason, 1
                else:
                    argv, env = self._argv(rec)
                    code = self.spawn(
                        argv,
                        str(self.jobs.dir(n) / "out"),
                        self.jobs.dir(n) / "log",
                        lambda pid, lstart: self._started(n, pid, lstart),
                        env_extra=env,
                    )
        except Exception as e:
            error = f"could not run: {type(e).__name__}: {str(e)[:150]}"
            with contextlib.suppress(Exception):
                self.jobs.append_log(n, f"dock: {error}\n")
        finally:
            with self._lock:
                self._current, self._pid, self._lstart = None, None, None
                cancelled = self._cancel
        if self._halt.is_set() and not cancelled and error is None and code != 0:
            error = "interrupted"
        try:
            self.jobs.finish(n, code, error)
        except Exception as e:
            self.emit(f"mesh: jobs: could not record the end of job {n}: {type(e).__name__}")
            return
        # worked out beside the next job, not before it: the sender's first request is then answered from the record
        threading.Thread(target=self._warm, args=(n,), daemon=True, name="mesh-jobs-hash").start()

    def _warm(self, n: int) -> None:
        with contextlib.suppress(Exception):
            self.jobs.warm_outputs(n)

    def _started(self, n: int, pid: int, lstart: str | None) -> None:
        self.jobs.set_pid(n, pid, lstart)
        with self._lock:
            self._pid, self._lstart = pid, lstart
            stop_now = self._cancel or self._halt.is_set()
        if stop_now:
            self._signal_current()
