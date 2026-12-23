"""dock doctor: a read-only check of the setup (core, plugins, planner, schedule, mesh) with a `fix:` line under each problem.

Each check is a small function that returns Check results and runs under a guard, so one that raises shows as a
`fail ... error:` line and the others still run. The slow probes (the runtime daemon, port probes, the LLM
endpoint, then the image inspects) run on daemon threads and are all awaited against one overall deadline; what is
not done by then shows as `warn ...: not checked in time`.
doctor itself builds, downloads, starts, writes and changes nothing; like every dock command, opening the dock home
makes its plugin/, logs/ and data/ folders on first use."""

from __future__ import annotations

import datetime
import http.client
import os
import re
import shlex
import shutil
import threading
import time
from collections.abc import Callable, Mapping
from concurrent.futures import Future
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from hostkit import isolation, server, uimsg, weights
from hostkit.launchd import Agent
from hostkit.manifest import ManifestError
from hostkit.mesh import identity, runner, tlsctx
from hostkit.mesh.share import ShareSettings
from hostkit.mesh.wire import MeshError
from hostkit.queue import Queue
from hostkit.schedule import Schedules

from src.commands import schedule
from src.config import paths
from src.util.meshfiles import read_peers
from src.util.proc import run_bounded
from src.util.threads import spawn as _spawn_thread

DAEMON_SECONDS = 5.0
IMAGE_SECONDS = 5.0
LLM_SECONDS = 3.0
PEER_SECONDS = 2.0
LAUNCHD_SECONDS = 3.0
STALE_SECONDS = 300  # the agent checks every minute
CERT_WARN_DAYS = 30
OVERALL_SECONDS = 9.5  # every probe is awaited against one deadline this long from the start
IMAGE_PARALLEL = 8
IMAGE_MISSING = ("no such image", "image not known", "no such object")
SLACK = 0.5  # beyond a probe's own timeout, for its thread to report
MAX_LIVE_PROBES = (
    32  # probe threads alive at once (hung ones from earlier runs of a shell count); no more are started
)
DISK_WARN_GB, DISK_FAIL_GB = 10, 2
GB = 1024**3
DEFAULT_LLM = "http://127.0.0.1:11434"
LLM_VAR = "DOCK_LLM_URL"
USAGE = "usage: dock doctor [plugin-id...]\n"
GROUPS = ("core", "plugins", "planner", "schedule", "mesh")


@dataclass
class Check:
    group: str  # one of GROUPS
    level: str  # "ok" | "warn" | "fail"
    subject: str
    detail: str
    fix: str | None = None


class _Busy(Exception):
    """A probe was not started: too many earlier probes are still running."""


_live = 0
_live_lock = threading.Lock()
BUSY = "not checked (earlier checks still running)"


def _live_probes() -> int:
    with _live_lock:
        return _live


def _spawn(fn: Callable, *args) -> Future:
    """`spawn`, but at most MAX_LIVE_PROBES threads at once: past that the future holds a _Busy error."""
    global _live
    with _live_lock:
        if _live >= MAX_LIVE_PROBES:
            busy: Future = Future()
            busy.set_exception(_Busy())
            return busy
        _live += 1

    def counted():
        global _live
        try:
            return fn(*args)
        finally:
            with _live_lock:
                _live -= 1

    return _spawn_thread(counted)


def _clean(text: object) -> str:
    return uimsg.sanitize(str(text))


def render(checks: list[Check]) -> list[str]:
    lines: list[str] = []
    for group in GROUPS:
        mine = [c for c in checks if c.group == group]
        if not mine:
            continue
        lines.append(_clean(group))
        for c in mine:
            lines.append(f"  {c.level:<4}  {_clean(c.subject)}: {_clean(c.detail)}")
            if c.fix:
                lines.append(f"        fix: {_clean(c.fix)}")
    failed = sum(c.level == "fail" for c in checks)
    warned = sum(c.level == "warn" for c in checks)
    ok = sum(c.level == "ok" for c in checks)
    lines.append(f"{failed} failed, {warned} warnings, {ok} ok")
    return lines


def _reason(e: BaseException) -> str:
    return (str(e).splitlines() or [""])[0] or type(e).__name__


def _guard(group: str, subject: str, fn: Callable[[], list[Check]]) -> list[Check]:
    try:
        return fn()
    except Exception as e:  # one broken check must not hide the others
        return [Check(group, "fail", subject, f"error: {_reason(e)[:200]}")]


# probes -----------------------------------------------------------------------------------------------------------
_run = run_bounded  # (exit code, output), killed with its process group past the timeout


def _http_get(url: str, timeout: float) -> int:
    """The status of GET <url>; no redirect is followed, nothing is sent. Raises OSError when nothing answers."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError(f"not an http(s) URL: {url}")
    cls = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
    conn = cls(parts.hostname, parts.port, timeout=timeout)
    try:
        conn.request("GET", "/")
        resp = conn.getresponse()
        resp.read(1)
        return resp.status
    except http.client.HTTPException as e:
        raise OSError(str(e)) from e
    finally:
        conn.close()


def _shown(url: str) -> str:
    """Only scheme://host[:port] of the URL: no userinfo, path, query or fragment is ever printed."""
    try:
        parts = urlsplit(url)
        host, port = parts.hostname, parts.port
        if not parts.scheme or not host:
            return "<invalid URL>"
    except ValueError:
        return "<invalid URL>"
    if ":" in host:
        host = f"[{host}]"
    return f"{parts.scheme}://{host}" + (f":{port}" if port is not None else "")


def _find_runtime(store) -> str:
    return isolation.resolve_runtime(isolation.config(store), store)


def _await(fut: Future, deadline: float):
    """The future's result; TimeoutError when it is not done by `deadline` (a monotonic time)."""
    return fut.result(timeout=max(0.0, deadline - time.monotonic()))


# core -------------------------------------------------------------------------------------------------------------
def _runtime_check(
    runtime: str | ManifestError, daemon: Future | None, deadline: float
) -> tuple[Check, bool]:
    if isinstance(runtime, ManifestError) or daemon is None:
        why = str(runtime) if isinstance(runtime, ManifestError) else "no container runtime"
        return Check(
            "core",
            "fail",
            "container runtime",
            why,
            "install Docker or Podman, or set [container] runtime in config.toml",
        ), False
    start = "start Docker (or Podman)"
    try:
        code, _out = _await(daemon, deadline)
    except _Busy:
        return Check("core", "warn", "container runtime", BUSY), False
    except TimeoutError:
        return Check(
            "core",
            "fail",
            "container runtime",
            f"{runtime}: daemon not answering in {DAEMON_SECONDS:g} s",
            start,
        ), False
    except Exception as e:
        return Check("core", "fail", "container runtime", f"{runtime}: {_reason(e)}", start), False
    if code != 0:
        return Check("core", "fail", "container runtime", f"{runtime}: daemon not answering", start), False
    return Check(
        "core", "ok", "container runtime", f"{Path(runtime).name} ({runtime}), daemon answering"
    ), True


def _config_check(store) -> list[Check]:
    try:
        store.config()
        isolation.config(store)
        paths.resolve(store, None, None, create=False)
    except ManifestError as e:
        fix = f"fix {Path(store.home) / 'config.toml'}"
        gone = re.fullmatch(r"\[paths\] out (.+): not an existing folder", str(e))
        if gone:
            fix = f"create it: mkdir -p {shlex.quote(gone[1])} (or fix the [paths] setting)"
        return [Check("core", "fail", "dock home, config", str(e), fix)]
    return [Check("core", "ok", "dock home, config", f"{store.home}")]


def _nearest(path: Path) -> Path:
    while not path.exists() and path != path.parent:
        path = path.parent
    return path


def _disk_check(store, hub: Path, disk_usage: Callable) -> list[Check]:
    by_device: dict[int, list[Path]] = {}
    for p in (Path(store.home), Path(hub)):
        here = _nearest(p)
        by_device.setdefault(os.stat(here).st_dev, []).append(here)
    out = []
    for places in by_device.values():
        free = disk_usage(places[0]).free / GB
        names = ", ".join(dict.fromkeys(str(p) for p in places))
        level = "fail" if free < DISK_FAIL_GB else "warn" if free < DISK_WARN_GB else "ok"
        out.append(
            Check(
                "core",
                level,
                "disk",
                f"{free:.1f} GB free on {names}",
                None if level == "ok" else "free up disk space (model weights and images are large)",
            )
        )
    return out


# plugins ----------------------------------------------------------------------------------------------------------
def _pick(index: dict, name: str) -> str | Check:
    """The installed id `name` stands for (exactly, or by its last dotted part), or the failing Check."""
    if name in index:
        return name
    near = sorted(pid for pid in index if pid.rsplit(".", 1)[-1] == name)
    if len(near) == 1:
        return near[0]
    if near:
        return Check(
            "plugins", "fail", name, f"matches several plugins: {', '.join(near)}", "name the full plugin id"
        )
    return Check("plugins", "fail", name, "not installed", "dock plugin install <path|id>")


class _Late(TimeoutError):
    """An image inspect that was never started, or was past the overall deadline (not its own timeout)."""


def _late(subject: str) -> Check:
    return Check("plugins", "warn", subject, "not checked in time")


def _busy(subject: str) -> Check:
    return Check("plugins", "warn", subject, BUSY)


def _image_check(m, inspect: Future, deadline: float) -> Check:
    subject = f"{m.id} image"
    try:
        code, out = _await(inspect, deadline)
    except _Busy:
        return _busy(subject)
    except TimeoutError:
        if not inspect.done() or isinstance(inspect.exception(), _Late):
            return _late(subject)
        return Check(  # the inspect itself ran out of time: the runtime is hung
            "plugins",
            "fail",
            subject,
            f"runtime did not answer in {IMAGE_SECONDS:g} s",
            "check the container runtime",
        )
    except Exception as e:
        return Check("plugins", "fail", subject, f"error: {_reason(e)}", "check the container runtime")
    if code == 0:
        return Check("plugins", "ok", subject, "built")
    first = (out.strip().splitlines() or [""])[0]
    if not first or any(w in out.lower() for w in IMAGE_MISSING):
        return Check("plugins", "fail", subject, "not built", f"dock plugin build {m.id}")
    return Check("plugins", "fail", subject, first[:200], "check the container runtime")


def _port_check(m, probe: Future, deadline: float) -> Check:
    try:
        return _await(probe, deadline)
    except _Busy:
        return _busy(f"{m.id} port")
    except TimeoutError:
        return _late(f"{m.id} port")
    except Exception as e:
        return Check("plugins", "fail", f"{m.id} port", f"error: {_reason(e)[:200]}")


def _plugin_checks(
    m, rt_ok: bool, inspect: Future | None, port: Future | None, deadline: float, hub, missing
):
    out: list[Check] = []
    if inspect is not None and rt_ok:
        out.append(_image_check(m, inspect, deadline))
    if m.weights is not None:
        lost = missing(m.weights, hub)
        total = len(m.weights.lock)
        if lost:
            short = m.id.rsplit(".", 1)[-1]
            out.append(
                Check(
                    "plugins",
                    "fail",
                    f"{m.id} weights",
                    f"{len(lost)} of {total} files missing",
                    f"run a {short} command once to download them (or `dock mesh pull {m.id}` from a paired machine)",
                )
            )
        else:
            out.append(Check("plugins", "ok", f"{m.id} weights", f"{total} files present"))
    if port is not None:
        out.append(_port_check(m, port, deadline))
    return out


# planner ----------------------------------------------------------------------------------------------------------
def _llm_check(get: Future | None, url: str, source: str, deadline: float, problem: str | None) -> Check:
    fix = f"start Ollama, or set {LLM_VAR} to its address (default {DEFAULT_LLM})"
    if problem is not None:
        return Check(
            "planner",
            "fail",
            "llm endpoint",
            f"invalid URL {url} ({source}): {problem}",
            f"set {LLM_VAR} to an http(s) URL",
        )
    try:
        assert get is not None
        _await(get, deadline)
    except _Busy:
        return Check("planner", "warn", "llm endpoint", BUSY)
    except TimeoutError:
        # unlike the image and port probes (warn: not checked in time), a late endpoint is a fail: a direct probe
        # with a clear answer, "not answering"
        return Check(
            "planner", "fail", "llm endpoint", f"{url} ({source}) not answering in {LLM_SECONDS:g} s", fix
        )
    except Exception as e:
        return Check("planner", "fail", "llm endpoint", f"{url} ({source}) not answering: {_reason(e)}", fix)
    return Check("planner", "ok", "llm endpoint", f"answering at {url} ({source})")


# schedule ---------------------------------------------------------------------------------------------------------
@dataclass
class _Scheduled:
    schedules: Schedules
    agent: Agent
    damaged: list[int]  # ids whose schedule file cannot be read
    loaded: Future | None = None  # launchd's answer, when there is one to ask for


def _schedule_begin(store, launch_agent: Callable) -> _Scheduled | None:
    """Read the schedule files and ask launchd about the agent; None with no schedule and no agent."""
    schedules = Schedules(store.home)  # reading creates nothing
    agent = launch_agent(store.home)
    found, damaged = schedules.read()
    if not found and not damaged and not schedule.installed(schedules, agent):
        return None
    s = _Scheduled(schedules, agent, damaged)
    if agent.supported() and schedules.agent().on:
        s.loaded = _spawn(agent.loaded)  # `launchctl print`: it changes nothing
    return s


def _ago(seconds: float) -> str:
    return f"{int(seconds)} s ago" if seconds < 120 else f"{int(seconds // 60)} min ago"


def _loaded_check(loaded: Future, deadline: float) -> list[Check]:
    again = "run dock doctor again"
    try:
        if _await(loaded, deadline):
            return []
    except _Busy:
        return [Check("schedule", "warn", "agent", BUSY, again)]
    except TimeoutError:
        return [Check("schedule", "warn", "agent", "launchd not checked in time", again)]
    except Exception as e:
        return [Check("schedule", "warn", "agent", f"cannot ask launchd: {_reason(e)[:200]}", again)]
    return [Check("schedule", "warn", "agent", "on, but not loaded in launchd", "dock schedule on")]


def _job_running(home: Path) -> bool:
    """Whether the agent is running a job now: it holds the queue's runner lock (probed without waiting)."""
    return (home / "queue" / "jobs").is_dir() and Queue(home).scheduled_runner()


def _agent_checks(store, s: _Scheduled, now: float, deadline: float) -> list[Check]:
    if not s.agent.supported():
        fix = "use schedules on a Mac, or remove each one: dock schedule rm <id>"
        return [Check("schedule", "warn", "agent", "schedules need macOS (launchd)", fix)]
    if s.schedules.agent_damaged():
        detail = "agent.json cannot be read, so the agent counts as off"
        return [Check("schedule", "warn", "agent", detail, "dock schedule on")]
    state = s.schedules.agent()
    if not state.on:
        return [Check("schedule", "warn", "agent", "off: schedules do not run", "dock schedule on")]
    out = _loaded_check(s.loaded, deadline) if s.loaded is not None else []
    if not os.path.exists(state.exe):
        fix = "run `dock schedule on` with the dock you use now"
        out.append(Check("schedule", "fail", "dock path", f"{state.exe} does not exist", fix))
    # `schedule on` writes env.json: until the first check after it is due, an old or no last check is no problem
    try:
        saved = s.agent.env.stat().st_mtime
    except FileNotFoundError:
        saved = None
    seen = max((t for t in (state.last_check, saved) if t is not None), default=None)
    if (seen is None or now - seen > STALE_SECONDS) and not _job_running(Path(store.home)):
        detail = "never" if state.last_check is None else _ago(now - state.last_check)
        fix = (
            "if the Mac just woke, run dock doctor again in a minute; "
            f"else see {s.agent.log} and run dock schedule on"
        )
        out.append(Check("schedule", "fail", "last check", detail, fix))
    if not out:
        last = state.last_check
        checked = "not checked yet" if last is None else f"last check {_ago(max(0.0, now - last))}"
        out = [Check("schedule", "ok", "agent", f"on, {checked}")]
    return out


def _schedule_checks(store, s: _Scheduled | None, now: Callable, deadline: float) -> list[Check]:
    if s is None:
        return []
    out = [
        Check("schedule", "warn", f"schedule {id}", "its file cannot be read; it does not run", f"dock schedule rm {id}")
        for id in s.damaged
    ]
    return out + _agent_checks(store, s, now().timestamp(), deadline)


# mesh -------------------------------------------------------------------------------------------------------------
@dataclass
class _Mesh:
    folder: Path
    ident: object = (
        None  # Identity, or the exception that made it unusable, or None when no identity exists yet
    )
    peers: object = None  # list of Peer, or the exception that made peers.json unreadable
    probes: list | None = None  # (peer, Future) per peer, when the identity is usable


def _pinned(probe: Callable, ident, p) -> bool:
    """Probe a peer, never without its fingerprint: tlsctx treats no fingerprint as pairing mode (no pin)."""
    if not isinstance(p.fingerprint, str) or not p.fingerprint:
        raise MeshError("peers.json entry has no fingerprint")
    return probe(ident, p.address, p.port, p.fingerprint, PEER_SECONDS)


def _mesh_begin(store, probe: Callable) -> _Mesh | None:
    """Read the mesh files as they are and start one probe per peer; None when there is no mesh folder."""
    folder = Path(store.home) / "mesh"
    if not folder.is_dir():
        return None
    m = _Mesh(folder)
    if (folder / "key.pem").exists() or (folder / "cert.pem").exists():
        try:
            m.ident = identity.read_only(store)
        except Exception as e:
            m.ident = e
    try:
        m.peers = read_peers(folder / "peers.json")
    except Exception as e:
        m.peers = e
    if isinstance(m.peers, list) and isinstance(m.ident, identity.Identity):
        m.probes = [(p, _spawn(_pinned, probe, m.ident, p)) for p in m.peers]
    return m


def _identity_check(m: _Mesh, now: Callable) -> Check:
    if m.ident is None:
        return Check("mesh", "ok", "identity", "none yet (made when you first pair)")
    if isinstance(m.ident, MeshError):
        return Check(
            "mesh", "fail", "identity", str(m.ident), f"delete {m.folder} and pair again (peers pair anew)"
        )
    if isinstance(m.ident, BaseException):
        return Check("mesh", "fail", "identity", f"error: {_reason(m.ident)[:200]}")
    end = identity.cert_expiry(m.ident)  # type: ignore[arg-type]
    current = now()
    if current.tzinfo is None:  # a naive time is taken as UTC
        current = current.replace(tzinfo=datetime.UTC)
    left = end - current
    fix = f"delete {m.folder} and pair again (peers pair anew)"
    if left <= datetime.timedelta(0):
        return Check("mesh", "fail", "identity", f"certificate expired on {end:%Y-%m-%d}", fix)
    if left < datetime.timedelta(days=CERT_WARN_DAYS):
        return Check(
            "mesh", "warn", "identity", f"certificate runs out on {end:%Y-%m-%d} ({left.days} days left)", fix
        )
    return Check("mesh", "ok", "identity", f"key and certificate match, valid until {end:%Y-%m-%d}")


def _gateway_check(store, peek: Callable) -> list[Check]:
    share = ShareSettings(store)
    try:
        sharing = share.jobs() or share.weights()
    except MeshError as e:
        return [Check("mesh", "warn", "gateway", str(e), f"fix or delete {share.path}")]
    if not sharing:
        return []
    st = peek(store)
    if st is None:
        return [
            Check(
                "mesh",
                "warn",
                "gateway",
                "jobs or model weights are shared but no gateway is running",
                "dock mesh serve (add --background to keep it running in the background)",
            )
        ]
    return [Check("mesh", "ok", "gateway", f"running on port {st.port}")]


def _peer_check(p, fut: Future, deadline: float) -> Check:
    where = f"{p.address}:{p.port}"
    fix = f"start 'dock mesh serve' on {p.name}, or 'dock mesh forget {shlex.quote(p.name)}'"
    try:
        up = _await(fut, deadline)
    except _Busy:
        return Check("mesh", "warn", p.name, BUSY)
    except TimeoutError:
        return Check("mesh", "warn", p.name, f"no answer within {PEER_SECONDS:g} s ({where})", fix)
    except Exception as e:  # the probe itself raised: it did not answer
        return Check("mesh", "warn", p.name, f"not answering ({where}): {_reason(e)[:100]}", fix)
    if up:
        return Check("mesh", "ok", p.name, f"answering ({where})")
    return Check("mesh", "warn", p.name, f"not answering ({where})", fix)


def _mesh_checks(store, m: _Mesh | None, now: Callable, peek: Callable, deadline: float) -> list[Check]:
    if m is None:
        return [Check("mesh", "ok", "mesh", "not set up")]
    out = [_identity_check(m, now)]
    out += _guard("mesh", "gateway", lambda: _gateway_check(store, peek))
    if isinstance(m.peers, BaseException):
        out.append(
            Check(
                "mesh",
                "fail",
                "peers",
                str(m.peers) if isinstance(m.peers, MeshError) else f"error: {_reason(m.peers)[:200]}",
                f"fix {m.folder / 'peers.json'}",
            )
        )
    elif not m.peers:
        out.append(Check("mesh", "ok", "peers", "none paired"))
    elif m.probes is None:
        out += [
            Check("mesh", "warn", p.name, "not checked: no usable identity")  # type: ignore[union-attr]
            for p in m.peers  # type: ignore[union-attr]
        ]
    else:
        out += [_peer_check(p, fut, deadline) for p, fut in m.probes]
    return out


# the run ----------------------------------------------------------------------------------------------------------
def run_checks(
    store,
    ids: list[str],
    *,
    find_runtime: Callable = _find_runtime,
    run: Callable = _run,
    disk_usage: Callable = shutil.disk_usage,
    accepts: Callable = server._accepts,
    healthy: Callable = server.healthy,
    http_get: Callable = _http_get,
    missing: Callable = weights.missing,
    live_servers: Callable = server._read,
    hub: Path = weights.HUB,
    env: Mapping[str, str] = os.environ,
    probe: Callable = tlsctx.probe,
    now: Callable = lambda: datetime.datetime.now(datetime.UTC),
    peek: Callable = runner.peek,
    launch_agent: Callable = Agent,
    **_seams,
) -> list[Check]:
    t0 = time.monotonic()
    overall = t0 + OVERALL_SECONDS
    # 1. start every slow probe
    try:
        runtime: str | ManifestError = find_runtime(store)
    except ManifestError as e:
        runtime = e
    daemon = None if isinstance(runtime, ManifestError) else _spawn(run, [runtime, "version"], DAEMON_SECONDS)

    url = env.get(LLM_VAR) or DEFAULT_LLM
    shown = _shown(url)
    source = LLM_VAR if env.get(LLM_VAR) else "default"
    problem = None
    try:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            problem = "not an http(s) URL"
        else:
            parts.port  # noqa: B018 - raises ValueError on a bad port
    except ValueError as e:
        problem = str(e)
    llm = _spawn(http_get, url, LLM_SECONDS) if problem is None else None

    index: dict = {}
    plan: list[tuple[str, object]] = []  # (id, Manifest)
    plugin_checks: list[Check] = []
    index_error: list[Check] = []
    try:
        index = store.index()
    except Exception as e:
        index_error = [Check("plugins", "fail", "plugin index", f"error: {_reason(e)[:200]}")]
    names: list[str] = list(ids)
    if not ids:
        names = sorted(index)
        if not index and not index_error:
            plugin_checks.append(Check("plugins", "ok", "plugins", "no plugins installed"))
    seen: set[str] = set()
    for name in names:
        pid = _pick(index, name) if ids else name
        if isinstance(pid, Check):
            plugin_checks.append(pid)
            continue
        if pid in seen:
            continue
        seen.add(pid)
        try:
            plan.append((pid, store.get(pid, any_api=True)))
        except Exception as e:
            plugin_checks.append(
                Check(
                    "plugins",
                    "fail",
                    pid,
                    f"manifest: {_reason(e)[:200]}",
                    f"dock plugin install <path> to reinstall {pid}",
                )
            )

    def probe_port(pid: str, m) -> Check:
        port = m.server.port
        subject = f"{pid} port"
        if not accepts(port):
            return Check("plugins", "ok", subject, f"{port} free")
        entry = live_servers(store).get(pid)
        if isinstance(entry, dict) and entry.get("port") == port and healthy(port, m.server.health):
            return Check("plugins", "ok", subject, f"{port} answered by dock's own server")
        return Check(
            "plugins",
            "fail",
            subject,
            f"port {port} is held by another program",
            f"stop the program using port {port}",
        )

    ports = {pid: _spawn(probe_port, pid, m) for pid, m in plan if getattr(m, "server", None) is not None}

    try:
        scheduled = _schedule_begin(store, launch_agent)
        schedule_error: Exception | None = None
    except Exception as e:
        scheduled, schedule_error = None, e

    try:
        mesh = _mesh_begin(store, probe)
        mesh_error: Exception | None = None
    except Exception as e:
        mesh, mesh_error = None, e

    # 2. collect, in report order
    out: list[Check] = []
    runtime_check, rt_ok = _runtime_check(runtime, daemon, min(overall, t0 + DAEMON_SECONDS + SLACK))
    out.append(runtime_check)

    sem = threading.BoundedSemaphore(IMAGE_PARALLEL)

    def inspect(tag: str) -> tuple[int, str]:
        if not sem.acquire(timeout=max(0.0, overall - time.monotonic())):
            raise _Late("no free slot")
        try:
            if time.monotonic() >= overall:
                raise _Late("past the deadline")
            return run([runtime, "image", "inspect", "--format", "{{.Id}}", tag], IMAGE_SECONDS)
        finally:
            sem.release()

    inspects: dict[str, Future] = {}
    if rt_ok:  # images are only asked after the daemon answered
        for pid, m in plan:
            inspects[pid] = _spawn(inspect, isolation.image_tag(m))

    out += _guard("core", "config", lambda: _config_check(store))
    out += _guard("core", "disk", lambda: _disk_check(store, hub, disk_usage))

    out += index_error
    if not rt_ok and plan:
        out.append(Check("plugins", "warn", "images", "skipped: no working container runtime"))
    for pid, m in plan:
        out += _guard(
            "plugins",
            pid,
            lambda pid=pid, m=m: _plugin_checks(
                m, rt_ok, inspects.get(pid), ports.get(pid), overall, hub, missing
            ),
        )
    out += plugin_checks

    def installed() -> list[Check]:
        have = store.index()
        return [
            Check("planner", "ok", name, "installed")
            if pid in have
            else Check("planner", "fail", name, "not installed", f"dock plugin install plugins/{name}")
            for name, pid in (("brain", "dev.dock.brain"), ("llm", "dev.dock.llm"))
        ]

    out += _guard("planner", "planner", installed)
    out += _guard(
        "planner",
        "llm endpoint",
        lambda: [_llm_check(llm, shown, source, min(overall, t0 + LLM_SECONDS + SLACK), problem)],
    )
    if schedule_error is not None:
        out.append(Check("schedule", "fail", "schedule", f"error: {_reason(schedule_error)[:200]}"))
    else:
        out += _guard(
            "schedule",
            "schedule",
            lambda: _schedule_checks(store, scheduled, now, min(overall, t0 + LAUNCHD_SECONDS + SLACK)),
        )
    if mesh_error is not None:
        out.append(Check("mesh", "fail", "mesh", f"error: {_reason(mesh_error)[:200]}"))
    else:
        out += _guard(
            "mesh",
            "mesh",
            lambda: _mesh_checks(store, mesh, now, peek, min(overall, t0 + PEER_SECONDS + SLACK)),
        )
    return out


def cmd_doctor(store, args: list[str], **seams) -> int:
    """0 when nothing failed, 1 when a check failed, 2 for a usage error."""
    if any(a.startswith("-") for a in args):
        import sys

        print(USAGE, file=sys.stderr, end="")
        return 2
    checks = run_checks(store, args, **seams)
    print("\n".join(render(checks)), flush=True)
    return 1 if any(c.level == "fail" for c in checks) else 0
