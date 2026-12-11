"""The sender side of mesh jobs: build a job from a command line, pick a paired machine, upload, and follow it.

  build_job    argv -> Job: the files the words name (and the whole --in folder when given), hashed, limits checked
  check_peer   one peer's answer to "would you run this?" (jcheck); choose_peer ranks the ones that say yes
  send         jsubmit, jput each file, jstart; any failure or cancel removes the half-sent job on the peer (jrm)
  list_jobs, follow_log, cancel, remove, get_outputs   the jobs this machine sent, by their id "<machine>-<number>"

What was sent is remembered in <home>/mesh/sent.json (0600, written atomically). Every network failure, refusal and
limit is a JobError whose text is meant for the user; Ctrl-C and `cancelled()` end as KeyboardInterrupt, leaving
nothing started on the peer. The protocol is the one of mesh/jobops.py.
"""

from __future__ import annotations

import builtins
import contextlib
import dataclasses
import hashlib
import json
import math
import os
import shutil
import socket
import stat
import time
from collections.abc import Callable, Collection, Iterable
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass
from pathlib import Path

from hostkit import uimsg
from hostkit.mesh import forward, jobops, jobs, tlsctx, wire
from hostkit.mesh import identity as ident
from hostkit.mesh.peers import Peer, Peers
from hostkit.mesh.pull import IDLE_SECONDS, chunks, throttled
from hostkit.mesh.wire import MeshError

HASH_CHUNK = 1 << 20  # bytes read at a time to hash a file
PROBE_SECONDS = 4.0  # all the peers are asked at once; the choice is made when this is over
MAX_PROBES = 64
SEND_CHUNK = 1 << 18  # bytes of a file written at a time
SEND_POLL = 1.0  # a blocked write is given up on this often, to look at `cancelled()` and the stall time
CALL_SECONDS = 10.0  # one small request and its answer
LIST_SECONDS = 4.0  # `dock jobs` is done within this, however many machines are down
OUTS_SECONDS = 300.0  # the first jouts of a job hashes its files on the peer: it may take minutes
MAX_REPLY = 2 << 20  # bytes of a counted answer (a list, a log piece) that are read
MAX_COUNT = 10**6  # the most a peer may report as waiting jobs
MAX_TIME = 4e9  # the latest timestamp (a date in 2096) taken from a peer
MAX_OUTPUT_BYTES = 50 * 1024**3  # what one job's outputs may add up to before they are refused
FREE_RESERVE = 1024**3  # bytes that must stay free on the disk after the outputs are written
MIN_RATE = 64 * 1024  # bytes per second below which a peer that has sent for RATE_GRACE seconds is cut
RATE_GRACE = 30.0
BUSY_TRIES = 5  # an upload a peer refuses as "busy" is tried this often
BUSY_WAIT = 1.0
RETRY_SECONDS = 60.0  # `log --follow` keeps trying this long when the peer is busy or unreachable
RETRY_BACKOFF = 0.5


class JobError(Exception):
    """Anything that stops a job operation; the text is for the user. `reasons`: one line per machine ruled out."""

    def __init__(self, message: str, reasons=()):
        super().__init__(message)
        self.reasons = list(reasons)


@dataclass(frozen=True)
class Upload:
    path: Path  # where the file is on this machine
    root: str  # "in" or "out": the folder it goes to on the peer
    rel: str  # its POSIX path below that folder
    size: int
    sha256: str


@dataclass
class Job:
    label: str
    kind: str  # "command" | "flow"
    args: list  # str, or {"file": i} for files[i]
    files: list[Upload]
    needs: list[tuple[str, str]]
    grants: list[str] | None = None
    flow: str | None = None
    has_in: bool = False

    def description(self) -> dict:
        """The JSON body of jsubmit."""
        return {
            "label": self.label,
            "kind": self.kind,
            "args": self.args,
            "files": [{"root": f.root, "rel": f.rel, "size": f.size, "sha256": f.sha256} for f in self.files],
            "needs": [list(n) for n in self.needs],
            "grants": self.grants,
            "flow": self.flow,
            "has_in": self.has_in,
        }

    @property
    def nbytes(self) -> int:
        return sum(f.size for f in self.files)


# building ----------------------------------------------------------------------------------------------------------
def _mib(n: int) -> str:
    return f"{n / 1024**2:.1f} MiB" if n < 1024**3 else f"{n / 1024**3:.2f} GiB"


def _digest(path: Path) -> tuple[int, str]:
    """(size, sha256) of a regular file, read in HASH_CHUNK pieces; the last component is never a link."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise JobError(f"{path} is not a regular file")
        digest, size = hashlib.sha256(), 0
        while chunk := os.read(fd, HASH_CHUNK):
            digest.update(chunk)
            size += len(chunk)
        return size, digest.hexdigest()
    finally:
        os.close(fd)


def _rel(path: Path, base: Path) -> str:
    rel = path.relative_to(base).as_posix()
    try:
        jobs.check_rel(rel)
    except jobs.JobRefused:
        raise JobError(
            f"can't send {uimsg.sanitize(rel)!r}: the name is not allowed (too long or odd characters)"
        ) from None
    return rel


def _real(folder) -> Path:
    return Path(folder).resolve()


def _locate(word: str, cwd: Path, in_dir: Path, out_dir: Path, in_given: bool):
    """(file, root, rel) when `word` names an existing regular file inside the input or output folder (links are
    resolved: one that leads out of both is not such a file), else None."""
    candidates = [cwd / word]
    if not os.path.isabs(word):
        candidates.append(out_dir / word)
    for candidate in candidates:
        try:
            real = candidate.resolve(strict=True)
            if not stat.S_ISREG(real.stat().st_mode):
                continue
        except OSError, ValueError, RuntimeError:
            continue
        if real.is_relative_to(in_dir):
            return real, ("in" if in_given else "out"), _rel(real, in_dir)
        if real.is_relative_to(out_dir):
            return real, "out", _rel(real, out_dir)
    return None


def _walk_in(in_dir: Path, add) -> None:
    for dirpath, dirs, names in os.walk(in_dir, followlinks=False):
        dirs.sort()
        for name in sorted(names):
            full = Path(dirpath, name)
            try:
                if not stat.S_ISREG(os.lstat(full).st_mode):
                    continue  # a link, a pipe, a socket: not sent
            except OSError:
                continue
            add(full, "in", _rel(full, in_dir))


def build_job(
    args: list[str],
    *,
    cwd,
    in_dir,
    out_dir,
    in_given: bool,
    needs: list[tuple[str, str]],
    kind: str = "command",
    grants: list[str] | None = None,
    flow: str | None = None,
    label: str | None = None,
) -> Job:
    """The job for the words `args`. A word that names an existing regular file inside `in_dir` or `out_dir` is
    uploaded and becomes {"file": i}; `in_given` (--in on the command line) adds every regular file under `in_dir`
    (links are not followed). Without it a file of `in_dir` goes to the peer's out/ folder, as the peer then uses
    that folder as the input folder too. The first word of a command is never a file. JobError, before any hashing or
    upload, when the files are over the limits."""
    if len(args) > jobs.MAX_ARGS:
        raise JobError(f"too many arguments ({len(args)}): a job takes at most {jobs.MAX_ARGS}")
    for word in args:
        if len(word) > jobs.MAX_ARG or "\0" in word:
            raise JobError(
                f"an argument is too long or has odd characters (at most {jobs.MAX_ARG} characters)"
            )
    cwd, in_real, out_real = Path(cwd), _real(in_dir), _real(out_dir)
    found: list[tuple[Path, str, str]] = []
    index: dict[tuple[str, str], int] = {}

    def add(path: Path, root: str, rel: str) -> int:
        key = (root, rel)
        if key in index:
            if found[index[key]][0] != path:
                raise JobError(f"two different files would both be sent as {root}/{rel}")
            return index[key]
        index[key] = len(found)
        found.append((path, root, rel))
        if len(found) > jobs.MAX_FILES:
            raise JobError(f"{len(found)} files or more, over the limit of {jobs.MAX_FILES} per job")
        return index[key]

    if in_given:
        _walk_in(in_real, add)
    words: list = []
    for pos, word in enumerate(args):
        hit = None if kind == "command" and pos == 0 else _locate(word, cwd, in_real, out_real, in_given)
        words.append(word if hit is None else {"file": add(*hit)})
    sizes = []
    for path, _, _ in found:
        try:
            sizes.append(os.lstat(path).st_size)
        except OSError as e:
            raise JobError(f"can't read {path}: {e.strerror or e}") from e
    if sum(sizes) > jobs.MAX_INPUT_BYTES:
        raise JobError(
            f"the files to send are {_mib(sum(sizes))}, over the limit of {_mib(jobs.MAX_INPUT_BYTES)} per job"
        )
    uploads = []
    for path, root, rel in found:
        try:
            size, digest = _digest(path)
        except OSError as e:
            raise JobError(f"can't read {path}: {e.strerror or e}") from e
        uploads.append(Upload(path, root, rel, size, digest))
    if label is None:
        shown = [w if isinstance(w, str) else uploads[w["file"]].rel for w in words]
        if kind == "command" and shown:
            shown[0] = shown[0].split(":", 1)[-1]
        label = " ".join(shown)
    label = "".join(c for c in label if c.isprintable())[: jobs.MAX_LABEL] or "job"
    return Job(label, kind, words, uploads, [tuple(n) for n in needs], grants, flow, in_given)


# asking a peer -------------------------------------------------------------------------------------------------------
def _say(peer: Peer, error: str) -> str:
    """The text for a refusal `error` of `peer` (peer-sent text is cleaned and cut)."""
    name = uimsg.sanitize(peer.name)
    if error == "unknown op":
        return f"{name} doesn't support jobs"
    if error == "not shared":
        return f"{name} doesn't accept jobs"
    if error == "no such job":
        return (
            f"{name} no longer has that job (finished jobs are deleted there after 7 days, or to make room)"
        )
    return f"{name} refused: {uimsg.sanitize(error)[:80]}"


def check_peer(me: ident.Identity, peer: Peer, job: Job, deadline: float) -> tuple[dict | None, str | None]:
    """(the jcheck answer, None) when `peer` would take the job now, else (None, why): "doesn't support jobs" (an
    older dock), "doesn't accept jobs" (sharing is off), "unreachable", or the peer's own reason ("missing plugin
    X", "queue full", ...). `deadline` is a time.monotonic() value for all of it."""
    request = {
        "op": "jcheck",
        "needs": [list(n) for n in job.needs],
        "bytes": job.nbytes,
        "files": len(job.files),
    }
    try:
        reply = forward.ask(me, peer, request, deadline)
    except MeshError, OSError:
        return None, "unreachable"
    queued = reply.get("queued")
    if (
        reply.get("ok") is True
        and type(queued) is int
        and 0 <= queued <= MAX_COUNT
        and isinstance(reply.get("running"), bool)
    ):
        return reply, None
    error = reply.get("error")
    if error == "unknown op":
        return None, "doesn't support jobs"
    if error == "not shared":
        return None, "doesn't accept jobs"
    return None, uimsg.sanitize(error)[:80] if isinstance(
        error, str
    ) and error else "gave an answer that can't be used"


@contextlib.contextmanager
def _local():
    """A failure of this machine's own mesh files (peers, identity) as a JobError."""
    try:
        yield
    except MeshError as e:
        raise JobError(uimsg.sanitize(str(e))) from e


def _me(store) -> ident.Identity:
    with _local():
        return ident.load_or_create(store)


def _paired_peers(store) -> list[Peer]:
    with _local():
        return Peers(store).list()


def _ruled_out(name: str, why: str) -> str:
    name = uimsg.sanitize(name)
    if why.startswith("doesn't "):
        return f"{name} {why}"
    if why == "unreachable":
        return f"{name} is unreachable"
    return f"{name}: {why}"


def choose_peer(
    store,
    job: Job,
    *,
    on: str | None = None,
    info=forward.peer_info,
    check=check_peer,
) -> tuple[Peer, list[str]]:
    """The paired machine to run `job` and one line per machine ruled out. Every machine (only `on` when given) is
    asked at once and the choice is made within PROBE_SECONDS: those that say yes to jcheck are ranked by jobs waiting
    or running there, GPU (cuda, mps, none, unknown), free memory, round trip, name. JobError, naming each machine and
    why, when there is none; the job never falls back to this machine."""
    peers = _paired_peers(store)
    if on is not None:
        peers = [p for p in peers if p.name == on]
        if not peers:
            raise JobError(f"{uimsg.sanitize(on)} is not paired (see: dock mesh peers)")
    if not peers:
        raise JobError("no machines are paired, so the job has nowhere to go: dock mesh pair")
    me = _me(store)
    end = time.monotonic() + PROBE_SECONDS
    answered: dict[str, tuple[dict | None, str | None]] = {}
    details: dict[str, tuple] = {}

    def probe(p: Peer) -> None:
        answered[p.name] = check(me, p, job, end)
        if answered[p.name][0] is not None:
            details[p.name] = info(me, p)

    pool = ThreadPoolExecutor(max_workers=max(1, min(len(peers), MAX_PROBES)))
    futures = {p.name: pool.submit(probe, p) for p in peers}
    wait(futures.values(), timeout=PROBE_SECONDS + 0.5)
    pool.shutdown(wait=False, cancel_futures=True)  # a peer that hangs ends on its own deadline
    ranked, out = [], []
    for p in peers:
        reply, why = answered.get(p.name, (None, "did not answer in time"))
        if reply is None:
            out.append(_ruled_out(p.name, why or "did not answer in time"))
            continue
        more = details.get(p.name, (None, None, 0.0))  # the answer is known, its details may be late: unknown
        i = more[0]
        mem = i.mem_avail if i is not None and i.mem_avail is not None else -1
        gpu = forward.GPU_RANK.get(i.gpu_kind or "", 3) if i is not None else 3
        ranked.append(((reply["queued"] + reply["running"], gpu, -mem, more[2], p.name), p))
    if not ranked:
        shown = "; ".join(out)
        raise JobError(
            shown
            if on is not None
            else f"no paired machine can run this job now ({shown}); it is not run here",
            out,
        )
    return min(ranked, key=lambda r: r[0])[1], out


# what was sent -------------------------------------------------------------------------------------------------------
@dataclass
class Record:
    """A job this machine sent. `last`: the status summary the peer gave last time, None before the first look."""

    peer_fp: str
    peer_name: str
    n: int
    label: str
    out_dir: str
    sent: float
    last: dict | None = None
    fetched: float | None = None  # when the outputs were fetched, None before


class Sent:
    """<home>/mesh/sent.json: what this machine sent, kept even when the peer is down (0600, written atomically)."""

    def __init__(self, store):
        try:
            self.dir = ident.mesh_dir(store)
        except OSError as e:
            raise JobError(f"can't read {Path(store.home) / 'mesh'}: {e.strerror or e}") from e
        self.path = self.dir / "sent.json"

    def list(self) -> builtins.list[Record]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []
        except OSError as e:
            raise JobError(f"can't read {self.path}: {e.strerror or e}") from e
        except ValueError:
            data = None
        names = {f.name for f in dataclasses.fields(Record)}
        try:
            if not isinstance(data, list):
                raise TypeError
            return [Record(**{k: v for k, v in d.items() if k in names}) for d in data]
        except TypeError, AttributeError:
            raise JobError(f"{self.path} is damaged; fix or delete it") from None

    @contextlib.contextmanager
    def _saving(self):
        """The records locked for a change; a failure of this machine's disk is a JobError."""
        try:
            with ident.locked(self.dir):
                yield
        except OSError as e:
            raise JobError(f"can't save {self.path}: {e.strerror or e}") from e

    def _write(self, records: builtins.list[Record]) -> None:
        raw = json.dumps([dataclasses.asdict(r) for r in records], indent=2)
        ident.write_atomic(self.path, raw.encode("utf-8"), 0o600)

    def add(self, record: Record) -> None:
        with self._saving():
            kept = [r for r in self.list() if (r.peer_fp, r.n) != (record.peer_fp, record.n)]
            self._write([*kept, record])

    def update(self, changes: Iterable[tuple[str, int, dict]]) -> None:
        """Set `last` of the records (peer fingerprint, number, summary)."""
        new = {(fp, n): last for fp, n, last in changes}
        with self._saving():
            records = self.list()
            for r in records:
                if (r.peer_fp, r.n) in new:
                    r.last = new[(r.peer_fp, r.n)]
            self._write(records)

    def set_fetched(self, peer_fp: str, n: int, when: float | None) -> None:
        """Set (or with None clear) the time the outputs of a job were fetched."""
        with self._saving():
            records = self.list()
            for r in records:
                if (r.peer_fp, r.n) == (peer_fp, n):
                    r.fetched = when
            self._write(records)

    def remove(self, peer_fp: str, n: int) -> None:
        with self._saving():
            self._write([r for r in self.list() if (r.peer_fp, r.n) != (peer_fp, n)])


def parse_id(text: str) -> tuple[str, int]:
    """("machine", number) of a job id "<machine>-<number>"; JobError for anything else."""
    name, dash, num = text.rpartition("-")
    if not dash or not name or not (num.isascii() and num.isdigit() and len(num) <= 16) or int(num) <= 0:
        raise JobError(
            f"'{uimsg.sanitize(text)[:80]}' is not a job id (they look like <machine>-<number>: dock jobs)"
        )
    return name, int(num)


# talking to a peer ---------------------------------------------------------------------------------------------------
class Unreachable(JobError):
    """The peer could not be reached or the connection broke: a later try may work."""


class Refused(JobError):
    """The peer answered {"ok": false, "error": ...}; `error` is its word, the message the text for the user."""

    def __init__(self, peer: Peer, error: str):
        super().__init__(_say(peer, error))
        self.error = error


@contextlib.contextmanager
def _reaching(peer: Peer):
    """Network and protocol failures of `peer` as a JobError."""
    try:
        yield
    except (MeshError, OSError) as e:
        why = uimsg.sanitize(str(e)) or type(e).__name__
        raise Unreachable(f"can't talk to {uimsg.sanitize(peer.name)}: {why}") from e


@contextlib.contextmanager
def _session(me: ident.Identity, peer: Peer, deadline: float | None):
    """(tls, io) of one pinned connection: `io` fails once `deadline` (monotonic) has passed, without one each wait
    is bounded by IDLE_SECONDS."""
    left = forward.CONNECT_SECONDS if deadline is None else deadline - time.monotonic()
    if left <= 0:
        raise TimeoutError("no answer in time")
    left = min(left, forward.CONNECT_SECONDS)
    with socket.create_connection((peer.address, peer.port), left) as sock:
        sock.settimeout(left)
        tls, _ = tlsctx.client_handshake(tlsctx.client_ctx(me), sock, peer.fingerprint)
        with tls:
            tls.settimeout(IDLE_SECONDS)
            yield tls, (tls if deadline is None else forward.Timed(tls, deadline))


def _accept(peer: Peer, reply: dict) -> dict:
    if reply.get("ok") is not True:
        error = reply.get("error")
        raise Refused(peer, error if isinstance(error, str) else "no reason given")
    return reply


def _call(me: ident.Identity, peer: Peer, request: dict, seconds: float = CALL_SECONDS) -> dict:
    """One request, one answer; JobError when it fails or the peer refuses."""
    with _reaching(peer):
        reply = forward.ask(me, peer, request, time.monotonic() + seconds)
    return _accept(peer, reply)


def _too_slow(done: int, total: int, started: float) -> bool:
    """Whether a transfer of `done` of `total` bytes since `started` (monotonic) must be cut: past the grace period it
    averages under MIN_RATE. An idle limit alone lets a peer that drips bytes hold the connection for ever."""
    elapsed = time.monotonic() - started
    return done < total and elapsed > RATE_GRACE and done / elapsed < MIN_RATE


def _read_paced(io, size: int, peer: Peer) -> bytes:
    """`size` bytes from `io`, cut when they come slower than MIN_RATE. The call deadline of a `forward.Timed` covers
    the request and the header; once the size is known the body gets the time the rate rule allows."""
    data, started = bytearray(), time.monotonic()
    if isinstance(io, forward.Timed):
        io.deadline = max(io.deadline, started + RATE_GRACE + size / MIN_RATE)
    while len(data) < size:
        piece = io.recv(min(1 << 16, size - len(data)))
        if not piece:
            raise MeshError("the connection ended early")
        data += piece
        if _too_slow(len(data), size, started):
            raise JobError(f"{uimsg.sanitize(peer.name)} is sending too slowly: the transfer was cut")
    return bytes(data)


def _call_body(me, peer: Peer, request: dict, deadline: float) -> tuple[dict, bytes]:
    """A request answered by a header with "size" and then that many bytes."""
    with _reaching(peer), _session(me, peer, deadline) as (_tls, io):
        wire.write_header(io, request)
        reply = _accept(peer, wire.read_header(io))
        size = reply.get("size")
        if type(size) is not int or not 0 <= size <= MAX_REPLY:
            raise JobError(f"{uimsg.sanitize(peer.name)} sent an answer that can't be used")
        return reply, _read_paced(io, size, peer)


def _lookup(store, job_id: str) -> tuple[Record, Peer | None]:
    """The record of `job_id` and the peer it was sent to (None when no longer paired)."""
    name, n = parse_id(job_id)
    peers = Peers(store)
    for r in Sent(store).list():
        with _local():
            peer = peers.by_fingerprint(r.peer_fp)
        if r.n == n and (peer.name if peer else r.peer_name) == name:
            return r, peer
    raise JobError(f"no job {uimsg.sanitize(job_id)[:80]} was sent from this machine (see: dock jobs)")


def fetched_at(store, job_id: str) -> float | None:
    """When the outputs of the job were fetched, None when they never were."""
    return _lookup(store, job_id)[0].fetched


def _paired(record: Record, peer: Peer | None) -> Peer:
    if peer is None:
        raise JobError(
            f"{uimsg.sanitize(record.peer_name)} is no longer paired, so its jobs can't be reached"
        )
    return peer


# sending -----------------------------------------------------------------------------------------------------------
def _submit(me, peer: Peer, job: Job) -> int:
    raw = json.dumps(job.description(), separators=(",", ":")).encode("utf-8")
    if len(raw) > jobops.MAX_BODY:
        raise JobError("the job description is too big to send (too many or too long arguments)")
    with _reaching(peer), _session(me, peer, time.monotonic() + CALL_SECONDS) as (_tls, io):
        wire.write_header(io, {"op": "jsubmit", "size": len(raw)})
        _accept(peer, wire.read_header(io))
        io.sendall(raw)
        n = _accept(peer, wire.read_header(io)).get("n")
    if not isinstance(n, int) or not _count(n):
        raise JobError(f"{uimsg.sanitize(peer.name)} sent an answer that can't be used")
    return n


def _put(
    me, peer: Peer, n: int, index: int, f: Upload, step, cancelled: Callable[[], bool], stall: float
) -> None:
    """One jput: the file's bytes, written until done; `step(bytes)` after each write. A write that accepts nothing
    for `stall` seconds ends it, `cancelled()` is looked at every SEND_POLL seconds."""
    name = uimsg.sanitize(peer.name)
    with _reaching(peer), _session(me, peer, None) as (tls, _io):
        wire.write_header(tls, {"op": "jput", "n": n, "index": index})
        ack = _accept(peer, wire.read_header(tls))
        if ack.get("size") != f.size:
            raise JobError(f"{name} asked for a size that is not the file's ({uimsg.sanitize(f.rel)})")
        try:
            fd = os.open(f.path, os.O_RDONLY | os.O_NOFOLLOW)
        except OSError as e:
            raise JobError(f"can't read {uimsg.sanitize(f.rel)}: {e.strerror or e}") from e
        try:
            tls.settimeout(SEND_POLL)
            moved, sent = time.monotonic(), 0
            while sent < f.size:
                try:
                    data = os.read(fd, min(SEND_CHUNK, f.size - sent))
                except OSError as e:
                    raise JobError(f"can't read {uimsg.sanitize(f.rel)}: {e.strerror or e}") from e
                if not data:
                    raise JobError(f"{uimsg.sanitize(f.rel)} changed while it was being sent")
                view, pos = memoryview(data), 0
                while pos < len(view):
                    if cancelled():
                        raise KeyboardInterrupt
                    try:
                        wrote = tls.send(view[pos:])
                    except TimeoutError:
                        if time.monotonic() - moved > stall:
                            raise JobError(f"{name} stalled: it took no data for {stall:g} seconds") from None
                        continue
                    pos += wrote
                    moved = time.monotonic()
                    step(wrote)
                sent += len(data)
        finally:
            os.close(fd)
        tls.settimeout(IDLE_SECONDS)
        _accept(peer, wire.read_header(tls))


def send(
    store,
    job: Job,
    peer: Peer,
    *,
    out_dir,
    progress: Callable[[int, int, str], None] | None = None,
    cancelled: Callable[[], bool] = lambda: False,
    stall: float = IDLE_SECONDS,
) -> str:
    """Upload `job` to `peer` and start it there; returns its id "<machine>-<number>" and remembers it (outputs go
    to `out_dir` unless told otherwise). `progress(bytes sent, bytes in all, file)` as bytes go. Any failure, Ctrl-C
    or `cancelled()` (KeyboardInterrupt) cancels and removes the job on the peer when it can (best effort; one that
    is already running is left cancelled there until the peer's own cleanup) and raises; the peer also deletes an
    upload nobody finishes."""
    sent = Sent(store)
    sent.list()  # a damaged record file fails now, not after the upload
    me = _me(store)
    report = throttled(progress) if progress is not None else None
    total, done = job.nbytes, [0]

    def step(nbytes: int) -> None:
        done[0] += nbytes
        if report is not None:
            report(done[0], total, label[0])

    label = [""]
    n = None
    try:
        n = _submit(me, peer, job)
        for index, f in enumerate(job.files):
            if cancelled():
                raise KeyboardInterrupt
            label[0] = f.rel
            for attempt in range(BUSY_TRIES):
                try:
                    _put(me, peer, n, index, f, step, cancelled, stall)
                    break
                except Refused as e:  # refused before any byte: another transfer may be ending
                    if e.error != "busy" or attempt == BUSY_TRIES - 1:
                        raise
                    _wait(BUSY_WAIT, cancelled)
                    if cancelled():
                        raise KeyboardInterrupt from None
        if cancelled():
            raise KeyboardInterrupt
        _call(me, peer, {"op": "jstart", "n": n})
        where = str(Path(out_dir).resolve())
        sent.add(Record(peer.fingerprint, peer.name, n, job.label, where, time.time(), None))
    except BaseException:
        if n is not None:  # a job that was started may already be claimed: stop it before it is deleted
            for op in ("jcancel", "jrm"):
                with contextlib.suppress(Exception):
                    forward.ask(me, peer, {"op": op, "n": n}, time.monotonic() + 3.0)
        raise
    return f"{peer.name}-{n}"


def _wait(seconds: float, cancelled: Callable[[], bool]) -> None:
    """Sleep `seconds`, ending early when `cancelled()` says so."""
    until = time.monotonic() + seconds
    while time.monotonic() < until and not cancelled():
        time.sleep(min(0.05, max(until - time.monotonic(), 0)))


# looking at what was sent --------------------------------------------------------------------------------------
@dataclass
class Row:
    """One line of `dock jobs`. `note`: why the state may be old (the peer can't be reached, the job is gone, ...)."""

    id: str
    peer: str
    n: int
    label: str
    status: str
    created: float | None
    started: float | None
    ended: float | None
    exit: int | None
    error: str | None
    sent: float
    note: str | None = None
    fetched: float | None = None
    # "ok" | "unreachable" (the peer gave no usable answer) | "gone" (the job or the peer is no more)
    reach: str = "ok"


def _num(v) -> float | None:
    """A timestamp from a peer: a finite number between 0 and MAX_TIME, else None."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    try:
        return v if math.isfinite(v) and 0 <= v <= MAX_TIME else None
    except OverflowError:
        return None


def _count(v) -> bool:
    """Whether `v` is a plain positive int that a JSON number of any language holds exactly (a job number)."""
    return type(v) is int and 0 < v < 2**53


def _summary(raw: dict) -> dict:
    """What is kept of a peer's job summary: known keys only, cleaned text, numbers checked."""
    status = raw.get("status")
    code = raw.get("exit")
    text = lambda v, cap: uimsg.sanitize(v)[:cap] if isinstance(v, str) else None  # noqa: E731
    return {
        "n": raw["n"] if _count(raw.get("n")) else None,
        "label": text(raw.get("label"), jobs.MAX_LABEL),
        "status": status if status in jobs.STATUSES else "unknown",
        "created": _num(raw.get("created")),
        "started": _num(raw.get("started")),
        "ended": _num(raw.get("ended")),
        "exit": code if type(code) is int and -1024 <= code <= 1024 else None,
        "error": text(raw.get("error"), 300),
    }


def _fetch_list(me, peer: Peer, deadline: float) -> dict[int, dict]:
    _reply, data = _call_body(me, peer, {"op": "jlist"}, deadline)
    try:
        listed = json.loads(data.decode("utf-8"))["jobs"]
        return {j["n"]: _summary(j) for j in listed if isinstance(j, dict) and _count(j.get("n"))}
    except UnicodeDecodeError, ValueError, KeyError, TypeError, RecursionError:
        raise JobError(f"{uimsg.sanitize(peer.name)} sent a list that can't be used") from None


def list_jobs(
    store, *, deadline: float = LIST_SECONDS, only: Collection[tuple[str, int]] | None = None
) -> list[Row]:
    """The jobs this machine sent, newest first, with their state as each peer reports it now. All peers are asked at
    once and the answer is ready within `deadline` seconds: one that is down, slow or refusing leaves its jobs at the
    last known state with a note. `only`: (peer fingerprint, number) pairs; when given, just those jobs are listed and
    only their peers asked."""
    sent = Sent(store)
    records = sent.list()
    if only is not None:
        records = [r for r in records if (r.peer_fp, r.n) in only]
    if not records:
        return []
    peers = {p.fingerprint: p for p in _paired_peers(store)}
    me = _me(store)
    end = time.monotonic() + deadline
    asked = sorted({r.peer_fp for r in records if r.peer_fp in peers})
    results: dict[str, dict[int, dict] | str] = {}

    def ask(fp: str) -> None:
        try:
            results[fp] = _fetch_list(me, peers[fp], end)
        except JobError as e:
            results[fp] = str(e)

    pool = ThreadPoolExecutor(max_workers=max(1, min(len(asked), MAX_PROBES)))
    futures = [pool.submit(ask, fp) for fp in asked]
    wait(futures, timeout=deadline + 0.3)
    pool.shutdown(wait=False, cancel_futures=True)
    rows, changes = [], []
    for r in sorted(records, key=lambda r: r.sent, reverse=True):
        peer = peers.get(r.peer_fp)
        name = peer.name if peer else r.peer_name
        got, note, reach = r.last, None, "ok"
        if peer is None:
            note, reach = "no longer paired: last known state", "gone"
        elif r.peer_fp not in results:
            note, reach = f"{uimsg.sanitize(name)} did not answer in time: last known state", "unreachable"
        elif isinstance(results[r.peer_fp], str):
            note, reach = f"{results[r.peer_fp]}: last known state", "unreachable"
        else:
            fresh = results[r.peer_fp].get(r.n)
            if fresh is None:
                note, reach = f"no longer on {uimsg.sanitize(name)} (deleted there): last known state", "gone"
            else:
                got = fresh
                changes.append((r.peer_fp, r.n, fresh))
        got = got or {}
        rows.append(
            Row(
                f"{name}-{r.n}",
                name,
                r.n,
                uimsg.sanitize(got.get("label") or r.label),
                got.get("status") or "unknown",
                got.get("created"),
                got.get("started"),
                got.get("ended"),
                got.get("exit"),
                got.get("error"),
                r.sent,
                note,
                r.fetched,
                reach,
            )
        )
    if changes:
        with contextlib.suppress(OSError, JobError):
            sent.update(changes)
    return rows


def follow_log(
    store,
    job_id: str,
    write: Callable[[bytes], None],
    *,
    follow: bool,
    cancelled: Callable[[], bool] = lambda: False,
    poll: float = 1.0,
    retry_for: float = RETRY_SECONDS,
    backoff: float = RETRY_BACKOFF,
) -> int:
    """Give the job's log to `write` (bytes) from the start; returns the bytes written. Without `follow` it ends at
    the end of what the log holds now; with it, when the job has finished and all of the log was read (or when
    `cancelled()` says so). The peer's answer is a piece of up to 1 MiB; `poll` seconds pass between looks when
    there was nothing new. When following, a peer that is busy or can't be reached is tried again, waiting `backoff`
    seconds and then longer, for up to `retry_for` seconds in a row before the error is raised."""
    record, peer = _lookup(store, job_id)
    peer = _paired(record, peer)
    me = _me(store)
    offset, failing, delay = 0, None, backoff
    while not cancelled():
        try:
            reply, data = _call_body(
                me, peer, {"op": "jlog", "n": record.n, "offset": offset}, time.monotonic() + CALL_SECONDS
            )
        except (Unreachable, Refused) as e:
            if not follow or (isinstance(e, Refused) and e.error != "busy"):
                raise
            failing = failing if failing is not None else time.monotonic()
            if time.monotonic() - failing > retry_for:
                raise
            _wait(delay, cancelled)
            delay = min(delay * 2, 5.0)
            continue
        failing, delay = None, backoff
        if data:
            write(data)
            offset += len(data)
            continue
        if not follow or reply.get("status") in jobs.FINISHED:
            break
        _wait(poll, cancelled)
    return offset


def cancel(store, job_id: str) -> str:
    """Cancel the job; the status the peer reports ("cancelled", or "running" until it has been stopped, or the
    final one of a job that had finished)."""
    record, peer = _lookup(store, job_id)
    peer = _paired(record, peer)
    reply = _call(_me(store), peer, {"op": "jcancel", "n": record.n})
    answer = reply.get("status")
    status = answer if isinstance(answer, str) and answer in jobs.STATUSES else "unknown"
    Sent(store).update([(record.peer_fp, record.n, {**(record.last or {"n": record.n}), "status": status})])
    return status


def retry(store, job_id: str, *, fresh: bool = False) -> str:
    """Queue a failed or cancelled job again on its peer, as the same job; how it will run: "resume" (a flow from the
    step that broke), "fresh" (a flow from step 1) or "command". An older peer that does not know the op is told apart."""
    record, peer = _lookup(store, job_id)
    peer = _paired(record, peer)
    try:
        reply = _call(_me(store), peer, {"op": "jretry", "n": record.n, "fresh": bool(fresh)})
    except Refused as e:
        if e.error == "unknown op":
            raise JobError(
                f"{uimsg.sanitize(peer.name)} doesn't support retrying jobs; update dock there"
            ) from None
        raise
    mode = reply.get("mode")
    if mode not in ("resume", "fresh", "command"):
        raise JobError(f"{uimsg.sanitize(peer.name)} sent an answer that can't be used")
    queued = {**(record.last or {"n": record.n}), "status": "queued"}
    queued.update(started=None, ended=None, exit=None, error=None)  # the earlier attempt's outcome is over
    Sent(store).update([(record.peer_fp, record.n, queued)])
    Sent(store).set_fetched(record.peer_fp, record.n, None)  # its new outputs are not fetched yet
    return mode


def remove(store, job_id: str, *, force: bool = False) -> None:
    """Delete the job on the peer and forget it here. A job that the peer no longer has, or whose peer is no longer
    paired, is only forgotten; a running one is refused. With `force` a peer that can't be reached is not an error:
    the record is dropped here and the peer's copy is left to its own 7 day cleanup."""
    record, peer = _lookup(store, job_id)
    if peer is not None:
        try:
            _call(_me(store), peer, {"op": "jrm", "n": record.n})
        except Unreachable:
            if not force:
                raise
        except Refused as e:
            if e.error == "running":
                raise JobError(
                    f"{uimsg.sanitize(job_id)} is running: cancel it first (dock jobs cancel {job_id})"
                ) from None
            if e.error != "no such job":
                raise
    Sent(store).remove(record.peer_fp, record.n)


# fetching outputs --------------------------------------------------------------------------------------------------
_HEX64 = frozenset("0123456789abcdef")


def _outputs(peer: Peer, data: bytes) -> list[dict]:
    """The checked list of a jouts answer: {rel, size, sha256} with a name that is safe to write below a folder."""
    bad = JobError(f"{uimsg.sanitize(peer.name)} sent a list of files that can't be used")
    try:
        files = json.loads(data.decode("utf-8"))["files"]
        if not isinstance(files, list) or len(files) > jobs.MAX_OUTPUTS:
            raise bad
        for f in files:
            jobs.check_rel(f["rel"])
            ok = type(f["size"]) is int and f["size"] >= 0
            if (
                not ok
                or not isinstance(f["sha256"], str)
                or len(f["sha256"]) != 64
                or set(f["sha256"]) - _HEX64
            ):
                raise bad
    except UnicodeDecodeError, ValueError, KeyError, TypeError, RecursionError, jobs.JobRefused:
        raise bad from None
    return files


def _free(folder: Path) -> int:
    return shutil.disk_usage(folder).free


def _rmdirs(folders: list[Path]) -> None:
    for folder in reversed(folders):
        with contextlib.suppress(OSError):  # not empty (something else was put there): left alone
            folder.rmdir()


def _folder(base: Path, parts: tuple[str, ...]) -> tuple[Path, list[Path]]:
    """(base/parts, the folders made now): folders get the mode the umask allows; none below `base` may be a link."""
    here, made = base, []
    for part in parts:
        here = here / part
        try:
            here.mkdir()
            made.append(here)
        except FileExistsError:
            pass
        except OSError as e:
            _rmdirs(made)
            raise JobError(f"can't create {here}: {e.strerror or e}") from e
        if here.is_symlink() or not here.is_dir():
            _rmdirs(made)
            raise JobError(f"won't write below {here}: it is a link or not a folder")
    return here, made


def _place(part: Path, folder: Path, name: str) -> Path:
    """Move the finished part file to folder/name, or folder/<stem>-1<suffix>, -2, ...: nothing is overwritten."""
    base = Path(name)
    for k in range(10_000):
        final = folder / (name if k == 0 else f"{base.stem}-{k}{base.suffix}")
        try:
            os.link(part, final)  # fails when the name is taken: the check and the creation are one step
        except FileExistsError:
            continue
        except OSError:  # a file system without hard links
            if os.path.lexists(final):
                continue
            os.rename(part, final)
            return final
        os.unlink(part)
        return final
    raise JobError(f"too many files called like {name} in {folder}")


def _get_one(
    me, peer: Peer, n: int, index: int, spec: dict, target: Path, step: Callable[[int], None]
) -> Path:
    """One output written below `target`. The part file's name is cut by bytes (file systems limit names in bytes);
    on any failure the part file and the folders made for this file are removed. Errors of this machine's disk are
    "can't write ...", never "can't talk to ..."."""
    rel = uimsg.sanitize(spec["rel"])
    parts = jobs.check_rel(spec["rel"])
    folder, made = _folder(target, parts[:-1])
    short = parts[-1].encode("utf-8")[:100].decode("utf-8", "ignore")
    part = folder / f".{short}.{os.urandom(4).hex()}.part"
    fd, placed = -1, False
    try:
        try:
            fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o666)
        except OSError as e:
            raise JobError(f"can't write {folder}: {e.strerror or e}") from e
        digest, got, started = hashlib.sha256(), 0, time.monotonic()
        with _reaching(peer), _session(me, peer, None) as (tls, _io):
            wire.write_header(tls, {"op": "jget", "n": n, "index": index})
            reply = _accept(peer, wire.read_header(tls))
            if reply.get("size") != spec["size"]:
                raise JobError(f"{uimsg.sanitize(peer.name)} announced another size than it listed")
            for chunk in chunks(tls, spec["size"], lambda: False, None):
                _write_all(fd, chunk, folder)
                digest.update(chunk)
                got += len(chunk)
                step(len(chunk))
                if _too_slow(got, spec["size"], started):
                    raise JobError(f"{uimsg.sanitize(peer.name)} is sending too slowly: the transfer was cut")
        if got != spec["size"]:
            raise JobError(f"{rel}: the connection ended early")
        if digest.hexdigest() != spec["sha256"]:
            raise JobError(f"{rel}: hash mismatch, the file was not saved")
        try:
            os.fsync(fd)  # a write error that only shows at flush time surfaces here
            on_disk = os.fstat(fd).st_size
        except OSError as e:
            raise JobError(f"can't write {folder}: {e.strerror or e}") from e
        if on_disk != spec["size"]:  # defensive: _write_all already finished every write
            raise JobError(
                f"{rel}: only {on_disk} of {spec['size']} bytes reached the disk, the file was not saved"
            )
        try:
            final = _place(part, folder, parts[-1])
        except OSError as e:
            raise JobError(f"can't write {folder}: {e.strerror or e}") from e
        placed = True
        return final
    finally:
        if fd >= 0:
            os.close(fd)
        with contextlib.suppress(FileNotFoundError):
            os.unlink(part)
        if not placed:
            _rmdirs(made)


def _write_all(fd: int, data: bytes, where: Path) -> None:
    """Write all of `data`: os.write may take less (a full disk, a signal)."""
    view = memoryview(data)
    while view:
        try:
            wrote = os.write(fd, view)
        except OSError as e:
            raise JobError(f"can't write {where}: {e.strerror or e}") from e
        if wrote <= 0:
            raise JobError(f"can't write {where}: the disk took no data")
        view = view[wrote:]


def get_outputs(
    store,
    job_id: str,
    *,
    to: Path | None = None,
    progress: Callable[[int, int, str], None] | None = None,
) -> list[Path]:
    """Fetch the files a finished job produced into the folder it was sent from (`to` instead when given), each
    checked against its sha256 and written under a part name first. A name already there is never overwritten: the
    new file becomes name-1.ext, name-2.ext. The paths written, in order; JobError (what was already written stays)
    when the job has not finished, the peer no longer has it, the folder is gone or a file arrives damaged."""
    record, peer = _lookup(store, job_id)
    peer = _paired(record, peer)
    target = Path(to) if to is not None else Path(record.out_dir)
    if not target.is_dir():
        hint = "" if to is not None else " (say where to put the files: --to FOLDER)"
        raise JobError(f"{target} is gone or not a folder{hint}")
    me = _me(store)
    try:
        _reply, data = _call_body(me, peer, {"op": "jouts", "n": record.n}, time.monotonic() + OUTS_SECONDS)
    except Refused as e:
        if e.error == "not finished":
            raise JobError(
                f"{uimsg.sanitize(job_id)} has not finished (or was cancelled): no outputs to get"
            ) from None
        raise
    files = _outputs(peer, data)
    total, done = sum(f["size"] for f in files), [0]
    if total > MAX_OUTPUT_BYTES:
        raise JobError(
            f"{uimsg.sanitize(peer.name)} has {_mib(total)} of output for this job, "
            f"over the limit of {_mib(MAX_OUTPUT_BYTES)}"
        )
    try:
        free = _free(target)
    except OSError as e:
        raise JobError(f"can't look at {target}: {e.strerror or e}") from e
    if free < total + FREE_RESERVE:
        raise JobError(
            f"not enough free space in {target}: the files are {_mib(total)} and {_mib(free)} is free "
            f"({_mib(FREE_RESERVE)} is kept free)"
        )
    report = throttled(progress) if progress is not None else None
    written = []
    for index, spec in enumerate(files):

        def step(nbytes: int, rel: str = spec["rel"]) -> None:
            done[0] += nbytes
            if report is not None:
                report(done[0], total, rel)

        written.append(_get_one(me, peer, record.n, index, spec, target, step))
    with contextlib.suppress(OSError, JobError):
        Sent(store).set_fetched(record.peer_fp, record.n, time.time())
    return written
