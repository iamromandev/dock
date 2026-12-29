"""serve validates names, a detached gateway answers a paired peer, stop ends it."""

import contextlib
import fcntl
import json
import os
import socket
import stat
import subprocess
import sys
import threading
import time

import pytest
from hostkit.manifest import ManifestError
from hostkit.mesh import runner, tlsctx, wire
from hostkit.mesh.peers import Peer, Peers
from hostkit.mesh.share import ShareSettings
from hostkit.mesh.wire import MeshError


class FakeStore:
    """index() and get() as the plugins installed in a Store give them: id -> manifest with an optional [server]."""

    def __init__(self, real, ports):
        self.home, self.logs_dir = real.home, real.logs_dir
        self.ports = ports

    def index(self):
        return {pid: {} for pid in self.ports}

    def get(self, pid):
        if pid not in self.ports:
            raise ManifestError(f"{pid} is not installed")
        port = self.ports[pid]
        return type("M", (), {"server": None if port is None else type("S", (), {"port": port, "local_only": False})()})()


@pytest.mark.parametrize("servers", [[], ["bogus"], ["image", "plain"], ["llm", "nope"]])
def test_serve_refuses_empty_unknown_and_server_less_names(store, servers):
    # bug: sharing a name that is not an installed plugin with a [server] (plain has none)
    fake = FakeStore(store, {"dev.dock.image": 7860, "dev.dock.plain": None})
    with pytest.raises(MeshError):
        runner.serve(fake, servers)
    assert runner.status(store) is None
    if (
        not servers
    ):  # ... except with no name at all while weight sharing is on (the gateway then only shares weights)
        ShareSettings(store).set_weights(True)
        assert runner.validate(fake, []) == {}


def test_shareable_names_are_llm_and_the_last_part_of_a_plugin_id(store):
    # bug: llm missing or on the wrong port, or the full plugin id used as the name
    fake = FakeStore(store, {"dev.dock.image": 7860, "dev.dock.plain": None})
    assert runner.shareable(fake) == {"llm": (11434, None), "image": (7860, "dev.dock.image")}


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_a_detached_gateway_records_its_state_answers_a_paired_peer_and_stop_ends_it(make_machine):
    # bug: state missing or world-readable, a detached process that does not serve, a second serve allowed, stop leaving it
    a_store, a = make_machine("a")
    _, b = make_machine("b")
    Peers(a_store).add(
        Peer(
            name="bee",
            fingerprint=b.fingerprint,
            address="127.0.0.1",
            port=0,
            proto=1,
            cert_pem=b.cert_pem.decode(),
        )
    )
    port = _free_port()
    st = runner.serve(a_store, ["llm"], background=True, port=port, bind="127.0.0.1")
    try:
        assert st is not None and st.port == port and st.servers == ["llm"] and st.pid != os.getpid()
        assert stat.S_IMODE((a_store.home / "mesh" / "serve.json").stat().st_mode) == 0o600
        assert json.loads((a_store.home / "mesh" / "serve.json").read_text())["pid"] == st.pid
        assert runner.status(a_store) == st
        assert tlsctx.probe(b, "127.0.0.1", port, a.fingerprint, 3.0)
        with pytest.raises(MeshError, match="already running"):
            runner.serve(a_store, ["llm"], background=True, port=_free_port(), bind="127.0.0.1")
    finally:
        stopped = runner.stop(a_store)
    assert stopped is True
    assert runner.status(a_store) is None
    assert not tlsctx.probe(b, "127.0.0.1", port, a.fingerprint, 1.0)
    assert runner.stop(a_store) is False
    assert "mesh: sharing llm" in (a_store.logs_dir / "mesh-gateway.log").read_text()


@pytest.mark.parametrize("pid", [None, 0, -1, 2**70])
def test_status_ignores_a_state_file_whose_pid_is_not_the_gateway(store, pid):
    # bug: stop signalling an unrelated process that reused the pid; or a damaged pid (0 and -1 name many processes)
    # read as a gateway that runs for ever, or crashing the check
    path = store.home / "mesh"
    path.mkdir(parents=True, exist_ok=True)
    (path / "serve.json").write_text(
        json.dumps(
            {
                "pid": os.getpid() if pid is None else pid,
                "lstart": "Thu Jan  1 00:00:00 1970",
                "port": 1,
                "servers": ["llm"],
                "started": 0,
            }
        )
    )
    assert runner.status(store) is None
    assert runner.stop(store) is False


def test_a_gateway_that_cannot_be_checked_keeps_its_record_and_is_not_signalled(store, monkeypatch):
    # bug: `ps` fails once, the record of a running gateway is deleted, and dock can never stop it again
    child = subprocess.Popen(["sleep", "60"])
    try:
        path = store.home / "mesh"
        path.mkdir(parents=True, exist_ok=True)
        lstart = runner.pidstart.fingerprint(child.pid)
        state = {"pid": child.pid, "lstart": lstart, "port": 1, "servers": ["llm"], "started": 0}
        (path / "serve.json").write_text(json.dumps(state))
        with monkeypatch.context() as m:
            m.setattr(runner.pidstart, "fingerprint", lambda pid: None)
            for look in (runner.status, runner.peek):
                st = look(store)
                assert st is not None and st.pid == child.pid
            with pytest.raises(MeshError, match="could not be checked"):
                runner.stop(store)
        assert child.poll() is None
        assert runner.status(store) is not None  # `ps` answers again
    finally:
        child.kill()
        child.wait()


def test_a_gateway_that_ignores_sigterm_and_cannot_be_checked_is_not_killed(store, monkeypatch, tmp_path):
    # bug: SIGKILL sent to a pid that may be another program's by now; or the error says that nothing was done
    asked = tmp_path / "asked"  # made by the child when SIGTERM reaches it
    code = (
        "import pathlib, signal, sys, time\n"
        "signal.signal(signal.SIGTERM, lambda *_: pathlib.Path(sys.argv[1]).touch())\n"
        "print('ready', flush=True)\n"
        "while True: time.sleep(60)\n"
    )
    child = subprocess.Popen([sys.executable, "-c", code, str(asked)], stdout=subprocess.PIPE, text=True)
    real = runner.pidstart.fingerprint
    try:
        assert child.stdout.readline() == "ready\n"
        path = store.home / "mesh"
        path.mkdir(parents=True, exist_ok=True)
        state = {"pid": child.pid, "lstart": real(child.pid), "port": 1, "servers": ["llm"], "started": 0}
        (path / "serve.json").write_text(json.dumps(state))
        monkeypatch.setattr(runner, "STOP_WAIT", 1.0)
        monkeypatch.setattr(runner.pidstart, "fingerprint", lambda pid: None if asked.exists() else real(pid))
        with pytest.raises(MeshError, match=r"asked the gateway to stop, but process \d+ could not be checked"):
            runner.stop(store)
        assert asked.exists() and child.poll() is None
        assert (path / "serve.json").exists()
    finally:
        child.kill()
        child.wait()
        child.stdout.close()


def test_a_record_without_a_start_time_counts_only_while_a_gateway_holds_the_lock(store):
    # bug: the gateway died and its pid went to another program: its record then blocks serve and stop for ever
    path = store.home / "mesh"
    path.mkdir(parents=True, exist_ok=True)
    state = {"pid": os.getpid(), "lstart": None, "port": 1, "servers": ["llm"], "started": 0}
    (path / "serve.json").write_text(json.dumps(state))
    lock = runner._lock(store)
    try:
        assert runner.peek(store) is not None and runner.status(store) is not None
        with pytest.raises(MeshError, match=rf"start time was not saved.*'kill {os.getpid()}'"):
            runner.stop(store)
    finally:
        os.close(lock)
    assert runner.peek(store) is None and (path / "serve.json").exists()  # a look changes nothing
    assert runner.status(store) is None and not (path / "serve.json").exists()


def test_a_gateway_starts_while_another_command_looks_at_the_lock(store):
    # bug: the short look that status takes at serve.lock makes a gateway that starts just then fail
    os.close(runner._lock(store))
    fd = os.open(store.home / "mesh" / "serve.lock", os.O_RDONLY)
    fcntl.flock(fd, fcntl.LOCK_SH)
    look = threading.Timer(0.05, os.close, [fd])
    look.start()
    try:
        os.close(runner._lock(store))
    finally:
        look.join()


@pytest.mark.parametrize(
    "ports, clash",
    [
        ({"dev.a.image": 7860, "dev.b.image": 7861}, ("dev.a.image", "dev.b.image")),
        ({"dev.x.llm": 7862}, ("dev.x.llm", "llm")),
    ],
)
def test_two_plugins_with_one_short_name_or_a_plugin_named_llm_are_refused_naming_both(store, ports, clash):
    # bug: the later plugin silently replacing the earlier (or Ollama) under the same name
    with pytest.raises(MeshError) as caught:
        runner.shareable(FakeStore(store, ports))
    assert all(name in str(caught.value) for name in clash)


def test_the_port_is_read_from_the_installed_manifest_each_time(store):
    # bug: a port fixed when serve started, after the plugin was reinstalled on another port or removed
    fake = FakeStore(store, {"dev.dock.image": 7860})
    resolve = runner._resolver(fake, runner.validate(fake, ["image", "llm"]))
    assert resolve("image") == 7860 and resolve("llm") == runner.LLM_PORT
    fake.ports["dev.dock.image"] = 7999
    assert resolve("image") == 7999
    fake.ports["dev.dock.image"] = None  # no [server] any more
    assert resolve("image") is None
    del fake.ports["dev.dock.image"]  # uninstalled
    assert resolve("image") is None


def test_the_gateway_log_is_rotated_to_one_old_file_past_its_cap(tmp_path):
    # bug: a log that grows without bound
    log = tmp_path / "mesh-gateway.log"
    fd = os.open(log, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        os.write(fd, b"x" * 20)
        runner._rotate_log(log, fd, 100)
        assert not (tmp_path / "mesh-gateway.log.1").exists()
        runner._rotate_log(log, fd, 10)
        os.write(fd, b"new")
    finally:
        os.close(fd)
    assert (tmp_path / "mesh-gateway.log.1").read_bytes() == b"x" * 20
    assert log.read_bytes() == b"new" and stat.S_IMODE(log.stat().st_mode) == 0o600


def _spawn(home, port, llm_port, out, pre=""):
    """The detached gateway's entry point on `home`, with Ollama's port replaced by `llm_port`."""
    code = (
        "import sys,time;from hostkit.mesh import runner;"
        f"runner.LLM_PORT={llm_port};{pre}sys.exit(runner._main([{str(home)!r},'{port}','127.0.0.1','llm']))"
    )
    return subprocess.Popen([sys.executable, "-c", code], stdout=out.open("w"), stderr=subprocess.STDOUT)


def _wait(predicate, seconds=10.0):
    deadline = time.monotonic() + seconds
    while not predicate() and time.monotonic() < deadline:
        time.sleep(0.05)
    return predicate()


def _paired(make_machine):
    a_store, a = make_machine("a")
    _, b = make_machine("b")
    Peers(a_store).add(
        Peer(
            name="bee",
            fingerprint=b.fingerprint,
            address="127.0.0.1",
            port=0,
            proto=1,
            cert_pem=b.cert_pem.decode(),
        )
    )
    return a_store, a, b


def _open(b, a, port, server):
    sock = socket.create_connection(("127.0.0.1", port), 5)
    tls, _ = tlsctx.client_handshake(tlsctx.client_ctx(b), sock, a.fingerprint)
    tls.settimeout(5)
    wire.write_header(tls, {"op": "open", "server": server})
    return tls


@pytest.mark.parametrize("hold", ["pipe", "start"])
def test_stop_ends_a_gateway_with_an_open_pipe_or_a_start_in_flight_without_a_kill(
    make_machine, tmp_path, hold
):
    # bug: close waiting for open pipes, or the loop waiting for an ensure thread, so stop ends in SIGKILL after 5 s
    a_store, a, b = _paired(make_machine)
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    held = []

    def accept():
        with contextlib.suppress(OSError):  # the listener is closed under it in the "start" case
            while True:
                held.append(listener.accept()[0])

    if hold == "pipe":
        threading.Thread(target=accept, daemon=True).start()
    marker = tmp_path / "ensuring"
    llm_port = listener.getsockname()[1]
    pre = ""
    if hold == "start":
        listener.close()  # nothing answers, so the gateway tries to start it
        pre = f"runner._ensurer=lambda s,p:(lambda n:(open({str(marker)!r},'w').close(),time.sleep(30)));"
    port = _free_port()
    proc = _spawn(a_store.home, port, llm_port, tmp_path / "out.txt", pre)
    try:
        assert _wait(lambda: runner.status(a_store) is not None)
        tls = _open(b, a, port, "llm")
        if hold == "pipe":
            assert wire.read_header(tls) == {"ok": True}
        else:
            assert _wait(marker.exists)
        began = time.monotonic()
        assert runner.stop(a_store) is True
        assert time.monotonic() - began < 4  # a SIGKILL fallback would take STOP_WAIT (5 s)
        assert proc.wait(5) == 0
        tls.close()
    finally:
        proc.kill()
        listener.close()


def test_a_second_gateway_on_one_home_is_refused_and_leaves_the_first_one_alone(make_machine, tmp_path):
    # bug: two serves racing past the status check, the later one overwriting serve.json and unlinking it on exit
    a_store, a, b = _paired(make_machine)
    first_port, second_port = _free_port(), _free_port()
    first = _spawn(a_store.home, first_port, 1, tmp_path / "first.txt")
    try:
        assert _wait(lambda: runner.status(a_store) is not None)
        second = _spawn(a_store.home, second_port, 1, tmp_path / "second.txt")
        assert second.wait(10) == 1
        assert "already running" in (tmp_path / "second.txt").read_text()
        st = runner.status(a_store)
        assert st is not None and st.pid == first.pid and st.port == first_port
        assert tlsctx.probe(b, "127.0.0.1", first_port, a.fingerprint, 3.0)
        assert not tlsctx.probe(b, "127.0.0.1", second_port, a.fingerprint, 0.5)
    finally:
        runner.stop(a_store)
        first.kill()
    assert not (a_store.home / "mesh" / "serve.json").exists()


def test_a_state_file_left_by_a_dead_gateway_is_ignored_and_replaced(make_machine):
    # bug: a crash that left serve.json blocking every later serve
    a_store, _a, _b = _paired(make_machine)
    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    dead.wait()
    state = a_store.home / "mesh" / "serve.json"
    state.write_text(
        json.dumps(
            {
                "pid": dead.pid,
                "lstart": "Thu Jan  1 00:00:00 1970",
                "port": 1,
                "servers": ["llm"],
                "started": 0,
            }
        )
    )
    st = runner.serve(a_store, ["llm"], background=True, port=_free_port(), bind="127.0.0.1")
    try:
        assert st is not None and st.pid != dead.pid
        assert json.loads(state.read_text())["pid"] == st.pid
    finally:
        runner.stop(a_store)


def test_stop_kills_a_gateway_that_ignores_sigterm(store, monkeypatch):
    # bug: the SIGKILL fallback missing, leaving a gateway that cannot be stopped
    monkeypatch.setattr(runner, "STOP_WAIT", 0.5)
    code = (
        "import signal,sys,time;from pathlib import Path;from hostkit.mesh import runner;from hostkit.store import Store;"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN);"
        f"runner._write_state(Store(Path({str(store.home)!r}), notice=lambda m: None), 1, ['llm']);time.sleep(60)"
    )
    proc = subprocess.Popen([sys.executable, "-c", code])
    try:
        assert _wait(lambda: runner.status(store) is not None)
        assert runner.stop(store) is True
        assert proc.wait(5) == -9
        assert not (store.home / "mesh" / "serve.json").exists()
    finally:
        proc.kill()
