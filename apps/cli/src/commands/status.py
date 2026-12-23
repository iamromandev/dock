"""dock status: one read-only screen of what dock is doing (this machine, servers, hosted apps, queue, schedule,
flow runs, mesh peers, sent jobs). Each section has its own collector and its own error guard."""

from __future__ import annotations

import dataclasses
import sys
import time
from collections import Counter
from collections.abc import Callable
from concurrent.futures import Future
from concurrent.futures import wait as wait_futures
from dataclasses import dataclass, field
from pathlib import Path

from hostkit import flowruns, server, timing, uimsg
from hostkit.host import apps
from hostkit.host.runtime import for_store
from hostkit.launchd import Agent
from hostkit.mesh import hostinfo, identity, jobclient, tlsctx
from hostkit.mesh.wire import MeshError
from hostkit.queue import Queue
from hostkit.schedule import Schedules

from src.commands import schedule
from src.commands.queue import describe
from src.util.meshfiles import read_json, read_peers
from src.util.threads import spawn

MAX_ROWS = 5
NET_SECONDS = 2.0
WATCH_SECONDS = 5.0


@dataclass
class Section:
    name: str
    header: str
    rows: list[str] = field(default_factory=list)  # already sanitized
    more: str | None = None  # the command that lists everything, shown when rows exceed MAX_ROWS


def _clean(text: object) -> str:
    return uimsg.sanitize(str(text))


def _age(seconds: float) -> str:
    s = max(0, int(seconds))
    for size, unit in ((86400, "d"), (3600, "h"), (60, "m")):
        if s >= size:
            return f"{s // size}{unit}"
    return f"{s}s"


def render(sections: list[Section]) -> list[str]:
    lines = []
    for sec in sections:
        lines.append(f"{sec.name}: {sec.header}")
        lines += [f"  {row}" for row in sec.rows[:MAX_ROWS]]
        if len(sec.rows) > MAX_ROWS and sec.more:
            lines.append(f"  … {len(sec.rows) - MAX_ROWS} more: {sec.more}")
    return lines


def _guard(name: str, collect: Callable[[], Section]) -> Section:
    try:
        return collect()
    except Exception as e:  # one broken source must not hide the others
        reason = (str(e).splitlines() or [type(e).__name__])[0] or type(e).__name__
        return Section(name, f"error: {_clean(reason)[:120]}")


def _gb(mb: object) -> str:
    return f"{mb / 1024:.1f}".removesuffix(".0") if isinstance(mb, int) and mb >= 0 else "unknown"


def _machine(facts: Callable[[], dict], available: Callable[[], int | None]) -> Section:
    f = facts()
    gpu = f.get("gpu") or {}
    kind = gpu.get("kind") or "unknown"
    name = f" ({gpu['name']})" if gpu.get("name") else ""
    return Section(
        "machine",
        _clean(f"{_gb(available())} / {_gb(f.get('memory_total_mb'))} GB free, GPU {kind}{name}"),
    )


def _start_servers(store, healthy: Callable[[int, str], bool]) -> list[tuple[str, dict, Future]]:
    live = server._read(store)
    entries = sorted((k, v) for k, v in live.items() if isinstance(v.get("port"), int))
    return [(k, v, spawn(healthy, v["port"], server._health_path(store, k))) for k, v in entries]


def _servers(started, now: float, deadline: float) -> Section:
    """`started`: what _start_servers gave (or the error it raised). Health checks run beside the network wait, so
    they only get what is left of `deadline` (a monotonic time)."""
    if isinstance(started, Exception):
        raise started
    if not started:
        return Section("servers", "none")
    wait_futures([f for _, _, f in started], timeout=max(0.0, deadline - time.monotonic()))
    rows = []
    for pid, e, f in started:
        ok = f.done() and f.result() is True  # a check that raised shows as the error line
        rows.append(
            _clean(
                f"{pid} {e['port']} up {server.uptime(now - float(e.get('started') or now))} "
                + ("ok" if ok else "not answering")
            )
        )
    return Section("servers", f"{len(rows)} running", rows)


def _hosted(store, runner) -> Section:
    found = apps.list_apps(runner if runner is not None else for_store(store))
    up = [a for a in found if a.status == "running"]
    if not found:
        return Section("hosted apps", "none")
    rows = [_clean(f"{a.name}  port {a.port if a.port is not None else '?'}") for a in up]
    return Section("hosted apps", f"{len(up)} running, {len(found) - len(up)} stopped", rows)


def _queue(store, now: float) -> Section:
    if not (Path(store.home) / "queue" / "jobs").exists():  # Queue() would create the folders
        return Section("queue", "none")
    jobs = Queue(store.home).jobs()
    if not jobs:
        return Section("queue", "none")
    counts = Counter(j.status for j in jobs)
    header = ", ".join(
        f"{counts[st]} {st}" for st in ("running", "queued", "failed", "done", "cancelled") if counts[st]
    )
    queued = [j for j in jobs if j.status == "queued"]
    shown = (
        [j for j in jobs if j.status == "running"]
        + [j for j in queued if j.ahead]
        + [j for j in queued if not j.ahead]
        + sorted((j for j in jobs if j.status == "failed"), key=lambda j: j.id, reverse=True)
    )
    rows = [_clean(f"job {j.id} {j.status} {_age(now - j.created)}  ") + describe(j) for j in shown]
    return Section("queue", header, rows, "dock queue list")


def _schedule(store, now: float, platform: str) -> Section:
    schedules = Schedules(store.home)  # reading creates nothing
    agent = Agent(store.home, platform=platform)
    found, damaged = schedules.read()
    if not found and not damaged and not schedule.installed(schedules, agent):
        return Section("schedule", "none")
    on = schedules.agent().on
    header = [f"agent {'on' if on else 'off'}"]
    if schedules.agent_damaged():
        header.append("agent.json cannot be read")
    if damaged:
        header.append(f"{len(damaged)} unreadable schedule file{'s' if len(damaged) != 1 else ''}")
    if not agent.supported():
        header.append("schedules need macOS")
    due = [(schedule.next_run(s, on, now), s) for s in found]
    due.sort(key=lambda d: (d[0] is None, d[0] or 0, d[1].id))  # missed ones last
    rows = [
        _clean(f"{'missed' if at is None else schedule.when(at)}  schedule {s.id}  {timing.describe(s.timing)}  ")
        + schedule.shown(s)
        for at, s in due
    ]
    return Section("schedule", ", ".join(header), rows, "dock schedule list")


def _runs(store, now: float) -> Section:
    listed = [
        r for r in flowruns.Runs(store.home).list() if r.status in ("failed", "interrupted") and r.has_folder
    ]
    if not listed:
        return Section("flow runs", "none")
    rows = []
    for r in listed:
        step = f"{(r.done or 0) + 1}/{r.total}" if r.total is not None else "?"
        rows.append(
            _clean(f"{r.name}  {r.status} at step {step}  {_age(now - r.created)}  {r.label or ''}").rstrip()
        )
    return Section("flow runs", f"{len(rows)} resumable", rows, "dock flow runs")


UNFINISHED = ("uploading", "queued", "running")


def _read_sent(path: Path) -> list[jobclient.Record]:
    """sent.json read as it is: Sent() would chmod <home>/mesh."""
    data = read_json(path)
    if data is None:
        return []
    names = {f.name for f in dataclasses.fields(jobclient.Record)}
    try:
        if not isinstance(data, list):
            raise TypeError
        return [jobclient.Record(**{k: v for k, v in d.items() if k in names}) for d in data]
    except TypeError, AttributeError:
        raise MeshError(f"{path} is damaged; fix or delete it") from None


class _Net:
    """The two network sections. Every peer is probed on a thread of its own, beside the job listing, and all are
    waited for at most NET_SECONDS + 0.3 s. Without a <home>/mesh folder nothing is touched, and the mesh files are
    read without the mesh classes (they chmod the folder and create it); only the network calls use them."""

    def __init__(self, store, local: bool, probe, list_jobs):
        self.store, self.local = store, local
        self.peers: list = []
        self.peers_error: Exception | None = None
        self.probes: dict[str, Future] = {}
        self.jobs: Future | None = None
        self.folder = Path(store.home) / "mesh"
        self.has_mesh = self.folder.is_dir()
        if not self.has_mesh:
            return
        try:
            self.peers = read_peers(self.folder / "peers.json")
        except Exception as e:  # only the peers section says so; sent jobs read their own file
            self.peers_error = e
        if local:
            return
        self.jobs = spawn(list_jobs or jobclient.list_jobs, store, deadline=NET_SECONDS)
        try:
            if self.peers:
                probe = probe or self._default_probe()
                self.probes = {p.fingerprint: spawn(probe, p) for p in self.peers}
        except Exception as e:  # e.g. no usable identity
            self.peers_error = e
        wait_futures([*self.probes.values(), self.jobs], timeout=NET_SECONDS + 0.3)

    def _default_probe(self):
        me = identity.load_or_create(self.store)  # only with a peer: the identity exists already

        def probe(p) -> bool:
            return tlsctx.probe(me, p.address, p.port, p.fingerprint, NET_SECONDS)

        return probe

    def online(self, peer) -> bool:
        f = self.probes.get(peer.fingerprint)
        return bool(f and f.done() and f.exception() is None and f.result() is True)

    def sections(self, now: float) -> tuple[Section, Section]:
        return _guard("mesh peers", lambda: self._peers()), _guard("sent jobs", lambda: self._sent(now))

    def _peers(self) -> Section:
        if self.peers_error is not None:
            raise self.peers_error
        if not self.peers:
            return Section("mesh peers", "none")
        if self.local:
            rows = [_clean(f"{p.name}  not checked") for p in self.peers]
            return Section("mesh peers", f"{len(rows)} paired, not checked", rows)
        up = [self.online(p) for p in self.peers]
        rows = [
            _clean(f"{p.name}  " + ("online" if ok else "not answering"))
            for p, ok in zip(self.peers, up, strict=True)
        ]
        return Section("mesh peers", f"{len(rows)} paired, {sum(up)} online", rows)

    def _sent(self, now: float) -> Section:
        if not self.has_mesh:
            return Section("sent jobs", "none")
        shown: list[tuple[str, str, float, str, bool]] = []  # id, status, sent, label, last known
        f = self.jobs
        if f is not None and f.done():
            shown = [
                (r.id, r.status, r.sent, r.label, r.reach != "ok") for r in f.result()
            ]  # raises its error
        else:  # --local, or the answer did not come in time
            for r in _read_sent(self.folder / "sent.json"):
                last = r.last if isinstance(r.last, dict) else {}
                shown.append(
                    (f"{r.peer_name}-{r.n}", str(last.get("status") or "unknown"), r.sent, r.label, True)
                )
        rows = [
            _clean(f"{i} {st} {_age(now - sent)}  {label}") + (" (last known)" if stale else "")
            for i, st, sent, label, stale in shown
            if st in UNFINISHED
        ]
        if not rows:
            return Section("sent jobs", "none")
        return Section("sent jobs", f"{len(rows)} unfinished", rows, "dock jobs list")


def _raise(e: Exception):
    raise e


def snapshot(
    store,
    *,
    local: bool,
    facts: Callable[[], dict] = hostinfo.facts,
    available: Callable[[], int | None] = hostinfo.available_mb,
    healthy: Callable[[int, str], bool] = server.healthy,
    runner=None,
    clock: Callable[[], float] = time.time,
    probe: Callable | None = None,
    list_jobs: Callable | None = None,
    platform: str = sys.platform,
    **_seams,
) -> list[str]:
    now = clock()
    deadline = time.monotonic() + NET_SECONDS + 0.3
    try:  # the health checks start now and run while the peers are asked
        started: object = _start_servers(store, healthy)
    except Exception as e:
        started = e
    try:
        net_sections = _Net(store, local, probe, list_jobs).sections(now)
    except Exception as e:  # the mesh folder itself cannot be looked at
        net_sections = tuple(_guard(n, lambda e=e: _raise(e)) for n in ("mesh peers", "sent jobs"))
    sections = [
        _guard("machine", lambda: _machine(facts, available)),
        _guard("servers", lambda: _servers(started, now, deadline)),
        _guard("hosted apps", lambda: _hosted(store, runner)),
        _guard("queue", lambda: _queue(store, now)),
        _guard("schedule", lambda: _schedule(store, now, platform)),
        _guard("flow runs", lambda: _runs(store, now)),
        *net_sections,
    ]
    return render(sections)


USAGE = "usage: dock status [--local] [--watch]\n"
CLEAR = "\x1b[H\x1b[2J"


def _isatty() -> bool:
    try:
        return sys.stdout.isatty()
    except OSError, ValueError:
        return False


def cmd_status(
    store,
    args: list[str],
    *,
    sleep: Callable[[float], None] = time.sleep,
    isatty: Callable[[], bool] = _isatty,
    head: Callable[[], None] | None = None,
    **seams,
) -> int:
    """`head()` prints what comes before the sections (the shell's own). 0; 2 for a usage error (an unknown or repeated option, --watch off a terminal); 130 on Ctrl-C in --watch."""
    if len(set(args)) != len(args) or any(a not in ("--local", "--watch") for a in args):
        print(USAGE, file=sys.stderr, end="")
        return 2
    local, watch = "--local" in args, "--watch" in args
    if watch and not isatty():
        print("dock: status: --watch needs a terminal", file=sys.stderr)
        print(USAGE, file=sys.stderr, end="")
        return 2
    try:
        while True:
            lines = snapshot(store, local=local, **seams)
            if watch:
                print(CLEAR, end="")
            if head is not None:
                head()
            print("\n".join(lines), flush=True)
            if not watch:
                return 0
            sleep(WATCH_SECONDS)
    except KeyboardInterrupt:
        return 130
