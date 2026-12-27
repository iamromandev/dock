"""A plugin's host-side server ([server] in plugin.toml): dock checks it before a command runs and starts it if down.

Only a server whose exact command line and port the user approved is started (Store.server_granted). A server that
dock started is recorded in $DOCK_HOME/servers.json, so it can be listed and stopped; one that was already running
(started by hand) is never recorded and never stopped.
"""

from __future__ import annotations

import contextlib
import errno
import fcntl
import http.client
import json
import os
import shutil
import signal
import socket
import subprocess
import tempfile
import time
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import TYPE_CHECKING

from hostkit.manifest import Manifest
from hostkit.pidstart import fingerprint as _fingerprint

if TYPE_CHECKING:  # the store calls stop() on remove and update: it must not be imported here at run time
    from hostkit.store import Store

MAX_BODY = 4096  # of a health answer, this much is read: the status says whether it is healthy
POLL = 0.25  # seconds between health checks while a server starts
ENV_KEEP = (
    "PATH",
    "HOME",
    "USER",
    "LOGNAME",
    "LANG",
    "TMPDIR",
)  # and LC_*, and the DOCK_* names the manifest lists


class ServerError(Exception):
    """The message is what the user sees ("dock: ...")."""


def healthy(port: int, path: str, timeout: float = 2.0) -> bool:
    """Whether GET http://127.0.0.1:<port><path> answers 200. A redirect is never followed; the body is not trusted."""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.request("GET", path)
        resp = conn.getresponse()
        resp.read(MAX_BODY)
        return resp.status == 200
    except OSError, http.client.HTTPException, ValueError:  # ValueError: a path that cannot be sent
        return False
    finally:
        conn.close()


# process identity -----------------------------------------------------------------------------------------------
def _alive(entry) -> bool:
    """Whether the record may still be the process dock started. One that cannot be checked right now counts as alive: a
    record that is dropped is never found again, and its server could not be stopped any more."""
    return _is_ours(entry) is not False


def _is_ours(entry) -> bool | None:
    """Whether the record is still the process dock started: the pid answers, leads its group, and started when it did.
    None when the process is there but its start time cannot be read (`ps` failed or was too slow)."""
    if not isinstance(entry, dict):
        return False
    pid, pgid, lstart = entry.get("pid"), entry.get("pgid"), entry.get("lstart")
    if not all(isinstance(n, int) and not isinstance(n, bool) and n > 1 for n in (pid, pgid)):
        return False
    if not isinstance(lstart, str) or not lstart:
        return False
    try:
        os.kill(pid, 0)
        if os.getpgid(pid) != pgid:
            return False
    except OSError:  # gone, or (PermissionError) not ours
        return False
    now = _fingerprint(pid)
    return None if now is None else now == lstart


def _reap(pid) -> bool:
    """Collect a finished child of ours (a zombie would still answer kill(pid, 0)). True when `pid` is no child still
    running: reaped now, reaped before, or not ours."""
    if not isinstance(pid, int) or pid <= 1:
        return True
    try:
        return os.waitpid(pid, os.WNOHANG)[0] == pid
    except ChildProcessError, OSError:
        return True


# registry -------------------------------------------------------------------------------------------------------
def _registry_path(store: Store) -> Path:
    return store.home / "servers.json"


def _write(store: Store, data: dict) -> None:
    path = _registry_path(store)
    fd, tmp = tempfile.mkstemp(dir=store.home, prefix=".servers-", suffix=".tmp")
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def _load(store: Store) -> tuple[dict, str | None]:
    """The records in the file, and why it could not be read (None when it could). Never writes."""
    path = _registry_path(store)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("not an object")
    except FileNotFoundError:
        return {}, None
    except (ValueError, OSError) as e:
        return {}, str(e)
    return data, None


def _read(store: Store) -> dict:
    """{plugin id: {pid, pgid, port, started, lstart}} of the servers still alive. Reads only: nothing is pruned."""
    data, _ = _load(store)
    for entry in data.values():
        if isinstance(entry, dict):
            _reap(entry.get("pid"))
    return {k: v for k, v in data.items() if _alive(v)}


@contextlib.contextmanager
def _registry(store: Store) -> Iterator[dict]:
    """The live records, under the registry's flock; what the body changes (and any prune) is written back on exit."""
    fd = os.open(store.home / "servers.json.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        raw, why = _load(store)
        if why is not None:
            path = _registry_path(store)
            store.notice(f"dock: {path} could not be read ({why}); treating it as empty")
        for entry in raw.values():
            if isinstance(entry, dict):
                _reap(entry.get("pid"))
        live = {k: v for k, v in raw.items() if _alive(v)}
        yield live
        if live != raw or why is not None:
            try:
                _write(store, live)
            except OSError:
                if why is None:
                    raise
    finally:
        os.close(fd)  # releases the lock


def running(store: Store) -> list[dict]:
    """The servers dock started that are still alive: {id, pid, pgid, port, started, lstart}."""
    with _registry(store) as live:
        return [{"id": k, **v} for k, v in live.items()]


def identity(record: dict) -> tuple[str, int, str]:
    """(id, pid, lstart) of a record: who started it, told apart from a later server of the same plugin."""
    return record["id"], record["pid"], record["lstart"]


def _record(
    store: Store,
    plugin_id: str,
    proc: subprocess.Popen,
    port: int,
    on_start: Callable[[dict], None] | None = None,
) -> dict | None:
    """Record the process; `on_start` hears of the record at once, so whoever owns it can stop it from then on."""
    lstart = _fingerprint(proc.pid)
    if lstart is None:
        if proc.poll() is None:
            raise OSError("cannot read the start time of the server process")
        return None  # it is gone already: _wait says so
    entry = {"pid": proc.pid, "pgid": proc.pid, "port": port, "started": time.time(), "lstart": lstart}
    with _registry(store) as live:
        # the server is its own session leader (start_new_session), so its pid is its group
        live[plugin_id] = entry
    record = {"id": plugin_id, **entry}
    if on_start is not None:
        on_start(record)
    return record


def _drop(store: Store, plugin_id: str) -> None:
    with _registry(store) as live:
        live.pop(plugin_id, None)


# stopping -------------------------------------------------------------------------------------------------------
def _group_gone(pid: int, pgid: int, until: float) -> bool:
    """Wait (reaping the leader) until nothing is left in the group, or until the monotonic time `until`."""
    while True:
        reaped = _reap(pid)
        try:
            os.killpg(pgid, 0)
        except ProcessLookupError:
            return True
        except PermissionError:  # macOS says this of a group that is only zombies, or one that is not ours
            if reaped:
                return True
        if time.monotonic() >= until:
            return False
        time.sleep(0.02)


def _stop_groups(groups: list[tuple[int, int]], grace: float) -> None:
    """SIGTERM every (pid, pgid) group at once; SIGKILL what is left after `grace` seconds (one deadline for all);
    reap the leaders. A group that is dock's own, or 0 or 1, is never signalled."""
    sent = []
    for pid, pgid in groups:
        if pgid <= 1 or pgid == os.getpgrp():  # never signal dock's own group, or every process
            continue
        try:
            os.killpg(pgid, signal.SIGTERM)
        except ProcessLookupError, PermissionError:  # gone, or not ours
            _reap(pid)
            continue
        sent.append((pid, pgid))
    until = time.monotonic() + grace
    left = [(pid, pgid) for pid, pgid in sent if not _group_gone(pid, pgid, until)]
    for _, pgid in left:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(pgid, signal.SIGKILL)
    until = time.monotonic() + 5.0
    for pid, pgid in left:
        _group_gone(pid, pgid, until)


def _stop_group(pid: int, pgid: int, grace: float) -> None:
    _stop_groups([(pid, pgid)], grace)


def _claim(
    store: Store, plugin_ids, expected: Mapping[str, tuple[int, str]] | None
) -> list[tuple[str, int, int]]:
    """Under the registry lock: drop the live records of these ids (only those matching `expected` (pid, lstart),
    when given) and return (id, pid, pgid) of each. The signals are sent after the lock is released. A record that
    cannot be checked stays, with a notice: its pid may be another process by now."""
    claimed, unsure = [], []
    with _registry(store) as live:
        for plugin_id in plugin_ids:
            entry = live.get(plugin_id)
            if entry is None or (
                expected is not None and expected.get(plugin_id) != (entry["pid"], entry["lstart"])
            ):
                continue
            if _is_ours(entry) is None:
                unsure.append((plugin_id, entry["pid"]))
                continue
            del live[plugin_id]
            claimed.append((plugin_id, entry["pid"], entry["pgid"]))
    for plugin_id, pid in unsure:
        store.notice(f"dock: did not stop the {plugin_id} server: process {pid} could not be checked; try again")
    return claimed


def stop(store: Store, plugin_id: str, grace: float = 5.0) -> bool:
    """Stop the server dock started for this plugin; False when dock started none, it is gone already, or it could not
    be checked (then a notice says so and the record stays)."""
    return bool(stop_many(store, [plugin_id], grace))


def stop_many(
    store: Store, plugin_ids, grace: float = 5.0, expected: Mapping[str, tuple[int, str]] | None = None
) -> list[str]:
    """Stop these servers together (those dock still has a record of, and with `expected` only those whose record is
    still the (pid, lstart) given for the id); the ids stopped. Takes about `grace`, whatever the number."""
    try:
        claimed = _claim(store, plugin_ids, expected)
    except OSError as e:
        store.notice(f"dock: cannot stop the servers: {e}")
        return []
    _stop_groups([(pid, pgid) for _, pid, pgid in claimed], grace)
    return [plugin_id for plugin_id, _, _ in claimed]


# listing --------------------------------------------------------------------------------------------------------
def uptime(seconds: float) -> str:
    """12s, 3m12s, 1h02m."""
    s = max(0, int(seconds))
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m{s % 60:02d}s"
    return f"{s // 3600}h{s % 3600 // 60:02d}m"


def _health_path(store: Store, plugin_id: str) -> str:
    try:
        spec = store.get(plugin_id, any_api=True).server
    except Exception:  # removed or unreadable since: the default path still says whether something answers
        spec = None
    return spec.health if spec is not None else "/health"


def list_lines(store: Store, now: float | None = None) -> list[str]:
    """One line per server dock started and that is still alive: id, port, pid, uptime, health (ok / not answering)."""
    now = time.time() if now is None else now
    return [
        f"{e['id']:<22} {e['port']:<6} {e['pid']:<7} {uptime(now - e['started']):<8} "
        + ("ok" if healthy(e["port"], _health_path(store, e["id"])) else "not answering")
        for e in running(store)
    ]


# starting -------------------------------------------------------------------------------------------------------
def _lock(store: Store, plugin_id: str, cancelled: Callable[[], bool]) -> int:
    """An exclusive lock on $DOCK_HOME/servers/<id>.lock: two docks never start the same server twice."""
    folder = store.home / "servers"
    folder.mkdir(parents=True, exist_ok=True)
    fd = os.open(folder / f"{plugin_id}.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return fd
            except BlockingIOError:
                if cancelled():
                    raise KeyboardInterrupt from None
                time.sleep(0.1)
    except BaseException:
        os.close(fd)
        raise


def _accepts(port: int) -> bool:
    try:
        socket.create_connection(("127.0.0.1", port), timeout=1.0).close()
    except OSError:
        return False
    return True


def _resolve(m: Manifest, cmd: str) -> str | None:
    if "/" in cmd:  # a path relative to the plugin folder (the manifest keeps it inside)
        path = (m.root / cmd).resolve()
        return (
            str(path) if path.is_file() and os.access(path, os.X_OK) and path.is_relative_to(m.root) else None
        )
    found = shutil.which(cmd)
    if found is None or not os.path.isabs(
        found
    ):  # a relative PATH entry would run something under the current folder
        return None
    return os.path.abspath(found)


def _env(m: Manifest, port: int) -> dict[str, str]:
    """What the server may see: a short allowlist, the DOCK_* names the plugin's own manifest lists, and its port."""
    own = {n for n in m.env if n.startswith("DOCK_")}
    env = {k: v for k, v in os.environ.items() if k in ENV_KEEP or k.startswith("LC_") or k in own}
    env["DOCK_SERVER_PORT"] = str(port)
    return env


def _open_log(log: Path, name: str) -> int:
    try:
        return os.open(log, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    except OSError as e:
        if e.errno == errno.ELOOP:
            raise ServerError(f"dock: cannot start the {name} server: {log} is a symlink") from e
        raise


def ensure(
    store: Store,
    m: Manifest,
    notice: Callable[[str], None],
    cancelled: Callable[[], bool],
    on_start: Callable[[dict], None] | None = None,
    prefetch: Callable[[Manifest], None] | None = None,
) -> dict | None:
    """Make sure the plugin's approved [server] answers; returns its record ({id, pid, pgid, port, started, lstart})
    when it was started now, else None. `on_start(record)` is called as soon as the record is written, before the
    wait for the health answer: a server that is recorded is always known to the caller.

    Raises ServerError (say it to the user) or KeyboardInterrupt (cancelled; what was started is stopped).
    """
    spec = m.server
    if spec is None or not store.server_granted(m):
        return None
    if healthy(spec.port, spec.health):
        return None
    name = m.id.rsplit(".", 1)[-1]
    if prefetch is not None:  # only when a start is needed; it must not raise (see mesh.pull.prefetch)
        prefetch(m)
        if cancelled():  # Ctrl-C during the copy: do not start anything
            raise KeyboardInterrupt
        if healthy(spec.port, spec.health):  # another dock started it during the copy
            return None
    try:
        return _start(store, m, name, notice, cancelled, on_start)
    except OSError as e:
        raise ServerError(f"dock: cannot start the {name} server: {e}") from e


def _start(
    store: Store,
    m: Manifest,
    name: str,
    notice: Callable[[str], None],
    cancelled: Callable[[], bool],
    on_start: Callable[[dict], None] | None,
) -> dict | None:
    spec = m.server
    assert spec is not None
    log = store.logs_dir / f"{m.id}-server.log"
    lock = _lock(store, m.id, cancelled)
    proc: subprocess.Popen | None = None
    try:
        if healthy(spec.port, spec.health):  # another dock started it while this one waited
            return None
        if _accepts(spec.port):
            raise ServerError(
                f"dock: port {spec.port} is in use but the {name} server does not answer; see {log}"
            )
        exe = _resolve(m, spec.cmd)
        if exe is None:
            raise ServerError(f"dock: cannot start the {name} server: {spec.cmd} not found")
        out = _open_log(log, name)
        try:
            proc = subprocess.Popen(
                [exe, *spec.args],
                cwd=m.root,
                env=_env(m, spec.port),
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                close_fds=True,
            )
        finally:
            os.close(out)
        record = _record(store, m.id, proc, spec.port, on_start)
        notice(f"starting {name} server… (log: {log})")
        _wait(m, proc, name, log, cancelled)
        return record
    except BaseException:
        if proc is not None:  # whatever went wrong, no process is left behind
            try:
                _stop_group(proc.pid, proc.pid, 5.0)
                proc.wait()
            finally:
                with contextlib.suppress(OSError):
                    _drop(store, m.id)
        raise
    finally:
        os.close(lock)  # releases the lock


def _wait(m: Manifest, proc: subprocess.Popen, name: str, log: Path, cancelled: Callable[[], bool]) -> bool:
    spec = m.server
    assert spec is not None
    end = time.monotonic() + spec.start_timeout
    while True:
        if cancelled():
            raise KeyboardInterrupt
        if proc.poll() is not None or time.monotonic() >= end:
            raise ServerError(f"dock: the {name} server did not start in {spec.start_timeout} s; see {log}")
        if healthy(spec.port, spec.health):
            return True
        time.sleep(POLL)
