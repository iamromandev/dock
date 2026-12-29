"""Run the gateway: `serve` (foreground or detached), `stop` and `status`.

The shared set and the process are recorded in <home>/mesh/serve.json (0600): {pid, lstart, port, servers, started}.
`lstart` is the process start time, so a pid the system gave to another process is never signalled.

A detached gateway is this module run as `python -m hostkit.mesh.runner` in its own session (the same way
server.py starts model servers), with its log lines in <home>/logs/mesh-gateway.log (5 MB, then it moves to
mesh-gateway.log.1, replacing the older one).

Only one gateway runs per home: it holds an exclusive lock on <home>/mesh/serve.lock for its whole life, which the
system releases when the process dies however it dies.
"""

from __future__ import annotations

import asyncio
import contextlib
import fcntl
import json
import os
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from hostkit import flow, pidstart, server
from hostkit.flowruns import Runs
from hostkit.inputs import InputSpec, check_values
from hostkit.manifest import ManifestError
from hostkit.mesh import identity as ident
from hostkit.mesh import localonly
from hostkit.mesh.gateway import ENSURE_SECONDS, Gateway
from hostkit.mesh.jobs import JobRunner, JobStore, LazyJobStore, jobs_root
from hostkit.mesh.peers import Peers
from hostkit.mesh.routes import LLM, server_name  # LLM: Ollama, which is not a plugin's [server]
from hostkit.mesh.share import ShareSettings
from hostkit.mesh.wire import DEFAULT_PORT, MeshError

LLM_PORT = 11434
START_WAIT = 10.0  # seconds a detached gateway has to write its state
STOP_WAIT = 5.0
LOG_CAP = 5 * 1024 * 1024
LOCK_WAIT = 0.5  # seconds a starting gateway waits for another command's short look at serve.lock
START_MARGIN = 15.0  # seconds a start may take beyond the plugin's own start_timeout


@dataclass(frozen=True)
class Status:
    pid: int
    port: int
    servers: list[str]
    started: float


def _state_path(store) -> Path:
    return ident.mesh_dir(store) / "serve.json"


def _log_path(store) -> Path:
    return store.logs_dir / "mesh-gateway.log"


def shareable(store) -> dict[str, tuple[int, str | None]]:
    """name -> (local port, plugin id or None for llm), for `llm` and every installed plugin with a [server] that is
    not `local_only`.
    The name of a plugin is the last part of its id; MeshError when two plugins (or a plugin and llm) have the same."""
    out: dict[str, tuple[int, str | None]] = {LLM: (LLM_PORT, None)}
    for pid in store.index():
        try:
            m = store.get(pid)
        except ManifestError:
            continue
        if m.server is not None and not m.server.local_only:
            short = server_name(pid)
            if short is None or short in out:
                short = short or LLM
                other = out[short][1] or "the built-in llm (Ollama)"
                raise MeshError(
                    f"{pid} and {other} would both be shared as '{short}': uninstall or rename one of them"
                )
            out[short] = (m.server.port, pid)
    return out


def refuse_local_only(store, servers: list[str], known: dict) -> None:
    """MeshError when one of `servers` that is not in `known` (what `shareable` gives) is a `local_only` plugin."""
    local = set()
    for pid in store.index():
        with contextlib.suppress(ManifestError):
            if localonly.is_local_only(store.get(pid)):
                local.add(server_name(pid))
    bad = [s for s in servers if s not in known and s in local]
    if bad:
        raise MeshError(localonly.stays_here(bad[0]))


def validate(store, servers: list[str]) -> dict[str, tuple[int, str | None]]:
    if not servers:
        share = ShareSettings(store)
        if share.weights() or share.jobs():  # a gateway that only shares model weights and/or jobs
            return {}
        raise MeshError("name at least one server to share")
    known = shareable(store)
    refuse_local_only(store, servers, known)
    bad = [s for s in servers if s not in known]
    if bad:
        raise MeshError(
            f"cannot share {', '.join(repr(b) for b in bad)}: not an installed plugin with a server "
            f"(shareable: {', '.join(sorted(known))})"
        )
    return {s: known[s] for s in dict.fromkeys(servers)}


def alive(store, pid: int, lstart: str | None) -> bool | None:
    """Whether `pid` is the gateway that wrote this state; None when that cannot be told: `ps` failed now, or as the
    gateway started (`lstart` is None). A gateway holds serve.lock for its whole life, so when nothing holds it, the
    state is a dead gateway's. Read-only: makes no folder or file."""
    ours = pidstart.same(pid, lstart)
    if ours is not None:
        return ours
    try:
        fd = os.open(Path(store.home) / "mesh" / "serve.lock", os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return None
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)  # shared: two looks at once do not take each other for a gateway
    except OSError:
        return None
    finally:
        os.close(fd)
    return False


def status(store) -> Status | None:
    """The running gateway, or None (a state file of a dead process is removed). One that cannot be checked right now
    counts as running: without its record it could not be stopped any more."""
    path = _state_path(store)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        pid, lstart = int(data["pid"]), data["lstart"]
        st = Status(pid, int(data["port"]), [str(s) for s in data["servers"]], float(data["started"]))
    except FileNotFoundError:
        return None
    except OSError, ValueError, KeyError, TypeError:
        with contextlib.suppress(OSError):
            path.unlink()
        return None
    if alive(store, pid, lstart) is False:
        with contextlib.suppress(OSError):
            path.unlink()
        return None
    return st


def peek(store) -> Status | None:
    """`status` for a read-only look: reads <home>/mesh/serve.json as it is (no folder is made) and never removes
    it. Dead or unreadable state is None; one that cannot be checked counts as running, as in `status`."""
    try:
        data = json.loads((Path(store.home) / "mesh" / "serve.json").read_text(encoding="utf-8"))
        pid, lstart = int(data["pid"]), data["lstart"]
        st = Status(pid, int(data["port"]), [str(s) for s in data["servers"]], float(data["started"]))
    except OSError, ValueError, KeyError, TypeError:
        return None
    return None if alive(store, pid, lstart) is False else st


def _write_state(store, port: int, servers: list[str]) -> None:
    me = os.getpid()
    state = {
        "pid": me,
        "lstart": pidstart.fingerprint(me),
        "port": port,
        "servers": servers,
        "started": time.time(),
    }
    ident.write_atomic(_state_path(store), json.dumps(state).encode("utf-8"), 0o600)


def _remove_own_state(store) -> None:
    """Unlink serve.json when it is this process's (never another gateway's)."""
    try:
        if int(json.loads(_state_path(store).read_text(encoding="utf-8"))["pid"]) == os.getpid():
            _state_path(store).unlink()
    except OSError, ValueError, KeyError, TypeError:
        pass


def _lock(store) -> int:
    """The exclusive serve.lock, held until the returned descriptor is closed; MeshError when another gateway holds it."""
    fd = os.open(ident.mesh_dir(store) / "serve.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    deadline = time.monotonic() + LOCK_WAIT
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fd
        except BlockingIOError:
            if time.monotonic() < deadline:  # it may only be `alive` having a look
                time.sleep(0.02)
                continue
            os.close(fd)
            raise MeshError("the mesh gateway is already running: stop it first with 'dock mesh stop'") from None
        except OSError:
            os.close(fd)
            raise


def _rotate_log(path: Path, fd: int, cap: int) -> None:
    """When `fd` is the log at `path` and it is over `cap` bytes: move it to <path>.1 and point `fd` at a new file."""
    try:
        held, named = os.fstat(fd), os.stat(path)
        if (held.st_dev, held.st_ino) != (named.st_dev, named.st_ino) or held.st_size <= cap:
            return
        os.replace(path, path.with_name(path.name + ".1"))
        fresh = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        os.dup2(fresh, fd)
        os.close(fresh)
    except OSError:
        pass


def _resolver(store, plan: dict[str, tuple[int, str | None]]):
    """The port of a shared name as the installed manifest has it now (None: gone, no [server] any more, or
    `local_only` now)."""

    def resolve(name: str) -> int | None:
        pid = plan[name][1]
        if pid is None:
            return LLM_PORT
        try:
            m = store.get(pid)
        except ManifestError:
            return None
        return None if m.server is None or m.server.local_only else m.server.port

    return resolve


def _ensure_seconds(store, plan: dict[str, tuple[int, str | None]]) -> float:
    """How long a start may take: the longest start_timeout of the shared plugins plus a margin."""
    budget = [0.0]
    for _port, pid in plan.values():
        if pid is not None:
            with contextlib.suppress(ManifestError, AttributeError):
                budget.append(float(store.get(pid).server.start_timeout))
    return max(budget) + START_MARGIN if max(budget) else ENSURE_SECONDS


def _ensurer(store, plan: dict[str, tuple[int, str | None]]):
    """Starts a shared plugin server that is down. server.ensure only starts a server the user approved when
    installing the plugin (it returns without doing anything otherwise), asks nothing, and the connection is then
    answered "not running"."""

    def ensure(name: str) -> None:
        pid = plan[name][1]
        if pid is not None:
            server.ensure(store, store.get(pid), lambda _m: None, lambda: False)

    return ensure


def _installed(store):
    """{plugin id: version} of the installed plugins that load, read when asked."""

    def have() -> dict[str, str]:
        out = {}
        for pid in store.index():
            try:
                out[pid] = store.get(pid).version
            except ManifestError:
                continue
        return out

    return have


def _barred(store):
    """Why no job may run one of these plugins now, or None: it is `local_only`, uses the server of one that is, or
    is installed but cannot be loaded (a reinstall may be swapping its folder), so nobody can tell. One that is not
    installed is not judged here: the job's other checks and its run say so."""

    def why(ids: set[str]) -> str | None:
        index = store.index()
        for pid in sorted(ids & index.keys()):
            at = pid
            try:
                m = store.get(pid)
                if localonly.is_local_only(m):
                    return localonly.not_for_peers(pid)
                for at in m.uses_servers:
                    if at in index and localonly.is_local_only(store.get(at)):
                        return localonly.not_for_peers(at, used_by=pid)
            except ManifestError:
                return f"plugin {at} cannot be loaded here now"
        return None

    return why


def _steps_of(path: str) -> set[str]:
    """The plugins the steps of a flow file run."""
    return {step.plugin for step in flow.load_toml(Path(path)).steps}


def _grants_for(store):
    """The grants summary of a flow file as this machine computes it, for the re-check before a flow job runs."""

    def grants(path: str) -> list[str]:
        return flow.grants_summary(flow.load_toml(Path(path)), store)

    return grants


def _run_check(store):
    """For a retried flow job: whether the flow run it kept can be resumed, decided from the job's own flow snapshot,
    parameters and folders (what its `dock flow run` child would record), never from anything the sender sent."""

    def check(flow_path: str, args: list[str], in_dir: str, out_dir: str, run: str):
        try:
            f = flow.load_toml(Path(flow_path))
            given: dict = {}
            for item in args:
                name, eq, value = item.partition("=")
                if not eq or name not in f.params or name in given:
                    return None, "the flow cannot be checked here"
                given[name] = (value == "true") if f.params[name]["type"] == "bool" else value
            specs = [InputSpec(n, p["type"], p["required"]) for n, p in f.params.items()]
            params = check_values(specs, given)
            return Runs(store.home).resumable(
                run, flow_text=flow.to_toml(f), params=params, in_dir=in_dir, out_dir=out_dir
            )
        except Exception:
            return None, "the flow cannot be checked here"

    return check


def _job_runner(store, jobstore, exe: str, emit) -> JobRunner:
    """The runner of the jobs peers send: it re-checks flow grants, the plugins a flow runs, pairing and (for a
    retry) the kept flow run."""
    return JobRunner(
        jobstore,
        exe,
        grants_for=_grants_for(store),
        steps_of=_steps_of,
        run_check=_run_check(store),
        sharing=ShareSettings(store).jobs,
        is_paired=lambda fp: Peers(store).by_fingerprint(fp) is not None,
        emit=emit,
    )


def _sharing_line(plan: dict, store, jobs_active: bool) -> str:
    """What the gateway says it shares: the servers, then model weights and jobs when those are on."""
    share = ShareSettings(store)
    try:
        extras = [
            name
            for name, on in (("model weights", share.weights()), ("jobs", jobs_active and share.jobs()))
            if on
        ]
    except MeshError:
        extras = []
    if plan:
        return ", ".join([*plan, *extras])
    return {
        ("model weights",): "model weights only",
        ("jobs",): "jobs only",
        ("model weights", "jobs"): "model weights and jobs",
    }.get(tuple(extras), "nothing")


def _jobs_on(store) -> bool:
    try:
        return ShareSettings(store).jobs()
    except MeshError:  # a share.json that cannot be read: off, as for every request
        return False


def _lazy_jobs(store, emit) -> LazyJobStore:
    """The job store, opened when first needed. While sharing is off the jobs folder is only checked (and a problem
    said once), never created and never fatal."""
    if not _jobs_on(store):
        try:
            jobs_root(store, create=False)
        except MeshError as e:
            emit(f"mesh: jobs are off, and when turned on they need another folder: {e}")
    return LazyJobStore(
        lambda: JobStore(
            jobs_root(store),
            installed=_installed(store),
            barred=_barred(store),
            forget_run=lambda name: Runs(store.home).discard(
                name
            ),  # the flow run of a deleted job goes with it
        )
    )


async def _run(store, servers: list[str], port: int, bind: str, emit, exe: str | None = None) -> None:
    """With `exe` (the dock executable) the gateway also keeps jobs sent by peers and runs them; which peers may
    send is the `share jobs` setting, read per request."""
    plan = validate(store, servers)
    lock = _lock(
        store
    )  # held while the gateway lives: a second one is refused here, before it binds or writes anything
    try:
        jobstore = job_runner = None
        if exe is not None:
            jobstore = _lazy_jobs(store, emit)
            if _jobs_on(store):
                jobstore.opened()  # sharing is on: a bad jobs folder stops the gateway here
            job_runner = _job_runner(store, jobstore, exe, emit)
        gw = Gateway(
            ident.load_or_create(store),
            Peers(store),
            {n: p for n, (p, _) in plan.items()},
            port=port,
            bind=bind,
            ensure=_ensurer(store, plan),
            resolve=_resolver(store, plan),
            emit=emit,
            ensure_seconds=_ensure_seconds(store, plan),
            store=store,
            jobstore=jobstore,
            job_runner=job_runner,
        )
        await gw.start()
        try:
            if job_runner is not None:
                # recovery may wait for a leftover child to stop: not on the event loop that serves the peers
                await asyncio.to_thread(job_runner.start)
            _write_state(store, gw.port, list(plan))
            stop = asyncio.Event()
            loop = asyncio.get_running_loop()
            for sig in (signal.SIGINT, signal.SIGTERM):
                loop.add_signal_handler(sig, stop.set)
            emit(f"mesh: sharing {_sharing_line(plan, store, exe is not None)} on port {gw.port}")
            await stop.wait()
        finally:
            if job_runner is not None:
                await asyncio.to_thread(job_runner.stop)
            await gw.close()
            _remove_own_state(store)
    finally:
        os.close(lock)


def serve(
    store,
    servers: list[str],
    background: bool = False,
    port: int = DEFAULT_PORT,
    bind: str = "0.0.0.0",
    exe: str | None = None,
) -> Status | None:
    """Share these servers. Foreground: runs until Ctrl-C or SIGTERM and returns None. Background: starts a detached
    gateway, waits until it listens, and returns its Status. MeshError when a name is wrong or one is already running.
    With `exe` (the dock executable) the gateway also keeps and runs the jobs peers send while `share jobs` is on."""
    validate(store, servers)
    if exe is not None and _jobs_on(store):
        jobs_root(store)  # a bad [mesh] jobs_dir is said here, not only in the detached gateway's log
    if status(store) is not None:
        raise MeshError("the mesh gateway is already running: stop it first with 'dock mesh stop'")
    if not background:

        def emit(line: str) -> None:
            print(f"{time.strftime('%H:%M:%S')} {line}", file=sys.stderr, flush=True)

        with contextlib.suppress(KeyboardInterrupt):
            asyncio.run(_run(store, servers, port, bind, emit, exe))
        return None
    log = _log_path(store)
    fd = os.open(log, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "hostkit.mesh.runner",
                str(store.home),
                str(port),
                bind,
                *(["--exe", exe] if exe is not None else []),
                *servers,
            ],
            stdin=subprocess.DEVNULL,
            stdout=fd,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            close_fds=True,
        )
    finally:
        os.close(fd)
    deadline = time.monotonic() + START_WAIT
    while time.monotonic() < deadline:
        st = status(store)
        if st is not None and st.pid == proc.pid:  # not another gateway's state
            return st
        if proc.poll() is not None:
            raise MeshError(f"the gateway did not start (exit {proc.returncode}); see {log}")
        time.sleep(0.05)
    with contextlib.suppress(OSError):
        proc.terminate()
    raise MeshError(f"the gateway did not start within {START_WAIT:.0f}s; see {log}")


def _is_gateway(store, pid: int, so_far: str) -> bool:
    """Whether `pid` may be signalled as the recorded gateway; False when the record or the process is gone. MeshError,
    starting with what was done `so_far`, when that cannot be checked: the pid may belong to another process by now."""
    try:
        data = json.loads(_state_path(store).read_text(encoding="utf-8"))
        lstart = data["lstart"]
        ours = data["pid"] == pid and alive(store, pid, lstart)
    except OSError, ValueError, KeyError, TypeError:
        return False
    if ours is None and lstart is None:  # trying again would not help
        raise MeshError(
            f"{so_far} process {pid} could not be checked, as its start time was not saved; "
            f"if it is the gateway, stop it with 'kill {pid}'"
        )
    if ours is None:
        raise MeshError(f"{so_far} process {pid} could not be checked; try again")
    return ours


def stop(store) -> bool:
    """Stop the gateway; False when none runs. MeshError when its process cannot be checked: before SIGTERM (nothing
    is changed), or before the SIGKILL of one that did not end in STOP_WAIT seconds (it was asked to stop)."""
    st = status(store)
    if st is None or not _is_gateway(store, st.pid, "did not stop the gateway:"):
        return False
    with contextlib.suppress(ProcessLookupError):
        os.kill(st.pid, signal.SIGTERM)
    deadline = time.monotonic() + STOP_WAIT
    while time.monotonic() < deadline:
        if status(store) is None:
            return True
        time.sleep(0.05)
    if not _is_gateway(store, st.pid, "asked the gateway to stop, but"):  # it ended just now
        return True
    with contextlib.suppress(ProcessLookupError):
        os.kill(st.pid, signal.SIGKILL)
    with contextlib.suppress(OSError):
        _state_path(store).unlink()
    return True


def _main(argv: list[str]) -> int:
    from hostkit.store import Store

    home, port, bind, *servers = argv
    exe = None
    if servers[:1] == ["--exe"] and len(servers) >= 2:
        exe, servers = servers[1], servers[2:]
    store = Store(Path(home), notice=lambda _m: None)

    def emit(line: str) -> None:
        _rotate_log(_log_path(store), 1, LOG_CAP)  # stdout is the log file of a detached gateway
        print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {line}", flush=True)

    try:
        asyncio.run(_run(store, servers, int(port), bind, emit, exe))
    except (MeshError, OSError) as e:
        print(f"mesh gateway failed: {e}", flush=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
