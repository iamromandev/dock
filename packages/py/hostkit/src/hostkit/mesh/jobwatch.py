"""Wait for jobs this machine sent: which ones to watch, and a stream of events as they end.

  targets   the (peer fingerprint, number) of the jobs to watch: those named, or every unfinished one
  watch     repeated, narrowed jobclient.list_jobs rounds; yields Ended (a job is over or gone), Reach (a peer can't be
            reached / answers again) and Waiting (counts of what is still being watched)

Nothing is printed or fetched here. Ctrl-C (KeyboardInterrupt) propagates; nothing is cancelled on the peers.
"""

from __future__ import annotations

import dataclasses
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass

from hostkit.mesh import jobclient, jobs
from hostkit.mesh.jobclient import Row, Sent
from hostkit.mesh.peers import Peers

INTERVAL = 10.0  # seconds between the starts of two rounds
UNFINISHED = ("uploading", "queued", "running")

Key = tuple[str, int]


@dataclass(frozen=True)
class Ended:
    """A watched job is over (`row.status` in jobs.FINISHED) or gone (`row.reach == "gone"`, `row.note` says why)."""

    row: Row


@dataclass(frozen=True)
class Reach:
    """A peer could not be reached (ok False, `note` why) or answers again (ok True)."""

    peer: str
    ok: bool
    note: str


@dataclass(frozen=True)
class Waiting:
    """Status -> number of jobs still watched, after a round in which at least one is."""

    counts: dict[str, int]


Event = Ended | Reach | Waiting


def targets(store, ids: Sequence[str]) -> list[Key]:
    """The jobs to watch. With `ids`: each one's (peer fingerprint, number), in order, without repeats; JobError for an
    unknown id, before anything is asked of a peer. Without: every job whose state is not known to be finished, the
    oldest first."""
    if ids:
        keys: list[Key] = []
        for job_id in ids:
            record, _peer = jobclient._lookup(store, job_id)
            key = (record.peer_fp, record.n)
            if key not in keys:
                keys.append(key)
        return keys
    open_ = [r for r in Sent(store).list() if r.last is None or r.last.get("status") in UNFINISHED]
    return [(r.peer_fp, r.n) for r in sorted(open_, key=lambda r: r.sent)]


def job_ids(store, keys: Sequence[Key]) -> list[str]:
    """The ids "<machine>-<number>" of `keys`, in order (no network)."""
    records = {(r.peer_fp, r.n): r.peer_name for r in Sent(store).list()}
    return list(_ids(store, keys, {k: records.get(k, "?") for k in keys}))


def _ids(store, keys: Sequence[Key], names: dict[Key, str]) -> dict[str, Key]:
    """job id -> key, with the peer's name as it is now (a renamed peer keeps being found)."""
    peers = Peers(store)
    out = {}
    for key in keys:
        peer = peers.by_fingerprint(key[0])
        out[f"{peer.name if peer else names[key]}-{key[1]}"] = key
    return out


def _removed(key: Key, name: str, record: jobclient.Record | None, last: Row | None) -> Row:
    """The row of a job whose record is gone from this machine's list: its last row, or what the record said."""
    if last is not None:
        return dataclasses.replace(last, reach="gone", note="removed on this machine")
    label = record.label if record else "job"
    status = ((record.last if record else None) or {}).get("status") or "unknown"
    sent = record.sent if record else 0.0
    return Row(
        f"{name}-{key[1]}", name, key[1], label, status, None, None, None, None, None, sent,
        "removed on this machine", None, "gone",
    )  # fmt: skip


def watch(
    store,
    keys: Sequence[Key],
    *,
    interval: float = INTERVAL,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> Iterator[Event]:
    """Look at the jobs `keys` every `interval` seconds (rounds are timed from their start) until each has ended
    or is gone. A peer is announced unreachable in the first round it fails and reachable again in the first round
    it answers; its jobs are not taken as ended on a stale state. A job whose record was removed here meanwhile is
    gone ("removed on this machine")."""
    records = {(r.peer_fp, r.n): r for r in Sent(store).list()}
    names = {k: records[k].peer_name if k in records else "?" for k in keys}
    remaining = list(keys)
    last: dict[Key, Row] = {}
    down: set[str] = set()
    while remaining:
        began = clock()
        rows = {r.id: r for r in jobclient.list_jobs(store, only=set(remaining))}
        by_id = _ids(store, remaining, names)
        found = {by_id[i]: r for i, r in rows.items() if i in by_id}
        for key in remaining:
            if key in found:
                last[key] = found[key]
        for peer in sorted({r.peer for r in found.values()}):
            mine = [r for r in found.values() if r.peer == peer]
            bad = next((r for r in mine if r.reach == "unreachable"), None)
            if bad is not None and peer not in down:
                down.add(peer)
                yield Reach(peer, False, bad.note or "")
            elif bad is None and peer in down:
                down.discard(peer)
                yield Reach(peer, True, "")
        still = []
        for key in remaining:
            row = found.get(key)
            if row is None:
                yield Ended(_removed(key, names[key], records.get(key), last.get(key)))
            elif row.reach == "gone" or (row.reach == "ok" and row.status in jobs.FINISHED):
                yield Ended(row)
            else:
                still.append(key)
        remaining = still
        if not remaining:
            return
        counts: dict[str, int] = {}
        order = [*jobs.STATUSES, "unknown"]
        for status in sorted((found[k].status for k in remaining if k in found), key=order.index):
            counts[status] = counts.get(status, 0) + 1
        yield Waiting(counts)
        sleep(max(0, interval - (clock() - began)))
