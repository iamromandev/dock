"""`dock mesh serve` with jobs: validation, the detached child's arguments, and the runner living with the gateway."""

import os
import signal
import socket
import threading

import pytest
from hostkit.mesh import runner, tlsctx, wire
from hostkit.mesh.peers import Peer, Peers
from hostkit.mesh.share import ShareSettings
from hostkit.mesh.wire import MeshError


@pytest.mark.parametrize(
    "weights, jobs, ok", [(False, False, False), (True, False, True), (False, True, True), (True, True, True)]
)
def test_a_gateway_with_no_server_name_needs_weights_or_jobs_sharing_on(store, weights, jobs, ok):
    # bug: "jobs only" refused with "name at least one server", or an empty gateway started with nothing shared
    ShareSettings(store).set_weights(weights)
    ShareSettings(store).set_jobs(jobs)
    if ok:
        assert runner.validate(store, []) == {}
    else:
        with pytest.raises(MeshError, match="name at least one server"):
            runner.validate(store, [])


def test_the_detached_child_is_given_the_dock_executable_before_the_server_names(store, monkeypatch):
    # bug: the exe lost on the way to the detached process (the jobs would never run)
    ShareSettings(store).set_jobs(True)
    seen = []

    class Dead:
        returncode = 1

        def __init__(self, argv, **kw):
            seen.append(argv)

        def poll(self):
            return 1

    monkeypatch.setattr(runner.subprocess, "Popen", Dead)
    with pytest.raises(MeshError):
        runner.serve(store, [], background=True, port=7, bind="127.0.0.1", exe="/opt/dock")
    assert (
        seen[0][-7:]
        == ["-m", "hostkit.mesh.runner", str(store.home), "7", "127.0.0.1", "--exe", "/opt/dock"][-7:]
    )
    with pytest.raises(MeshError):
        runner.serve(store, [], background=True, port=7, bind="127.0.0.1")
    assert "--exe" not in seen[1]


def test_the_child_entry_point_reads_the_exe_option_and_leaves_the_server_names(store, monkeypatch):
    # bug: "--exe" taken for a server name, or the exe ignored
    got = {}

    async def fake_run(st, servers, port, bind, emit, exe=None):
        got.update(servers=servers, port=port, bind=bind, exe=exe)

    monkeypatch.setattr(runner, "_run", fake_run)
    assert runner._main([str(store.home), "9", "0.0.0.0", "--exe", "/opt/dock", "llm", "image"]) == 0
    assert got == {"servers": ["llm", "image"], "port": 9, "bind": "0.0.0.0", "exe": "/opt/dock"}
    assert runner._main([str(store.home), "9", "0.0.0.0", "llm"]) == 0
    assert got["exe"] is None and got["servers"] == ["llm"]


class Spy:
    """Stands for JobRunner: records its life, runs nothing."""

    events: list[str] = []

    def __init__(self, jobs, exe, **kw):
        self.events.append(f"new {exe}")

    def start(self):
        self.events.append("start")

    def stop(self):
        self.events.append("stop")

    def wake(self):
        pass

    def cancel(self, n):
        return False


def run_gateway(store, exe, make_machine, probe):
    """Run runner._run in this thread (it needs the main thread's signals) until `probe` has run; its result."""
    _, b = make_machine("b")
    Peers(store).add(
        Peer(
            name="b",
            fingerprint=b.fingerprint,
            address="127.0.0.1",
            port=0,
            proto=1,
            cert_pem=b.cert_pem.decode(),
        )
    )
    lines, out = [], {}
    ready = threading.Event()

    def emit(line):
        lines.append(line)
        if line.startswith("mesh: sharing"):
            ready.set()

    def client():
        assert ready.wait(10)
        try:
            st = runner.status(store)
            sock = socket.create_connection(("127.0.0.1", st.port), 5)
            tls, _ = tlsctx.client_handshake(tlsctx.client_ctx(b), sock, probe["fp"])
            tls.settimeout(5)
            wire.write_header(tls, {"op": "jlist"})
            out["reply"] = wire.read_header(tls)
        finally:
            os.kill(os.getpid(), signal.SIGTERM)

    t = threading.Thread(target=client)
    t.start()
    import asyncio

    try:
        asyncio.run(runner._run(store, [], 0, "127.0.0.1", emit, exe))
    finally:
        t.join(10)
    return lines, out


def test_the_job_runner_starts_with_the_gateway_serves_the_job_ops_and_stops_with_it(
    store, make_machine, monkeypatch
):
    # bug: a gateway that answers job ops without a runner behind them, or a runner left running after stop
    from hostkit.mesh import identity as ident

    Spy.events = []
    monkeypatch.setattr(runner, "JobRunner", Spy)
    ShareSettings(store).set_jobs(True)
    me = ident.load_or_create(store)
    lines, out = run_gateway(store, "/opt/dock", make_machine, {"fp": me.fingerprint})
    assert out["reply"]["ok"] is True and out["reply"]["size"] > 0
    assert Spy.events == ["new /opt/dock", "start", "stop"]
    assert any("jobs only" in line for line in lines)


def test_without_a_dock_executable_job_ops_are_answered_not_shared(store, make_machine, monkeypatch):
    # bug: jobs accepted (and never run) by a gateway that does not know where dock is
    from hostkit.mesh import identity as ident

    Spy.events = []
    monkeypatch.setattr(runner, "JobRunner", Spy)
    ShareSettings(store).set_jobs(True)
    ShareSettings(store).set_weights(True)
    me = ident.load_or_create(store)
    lines, out = run_gateway(store, None, make_machine, {"fp": me.fingerprint})
    assert out["reply"] == {"ok": False, "error": "not shared"} and Spy.events == []
    assert any("model weights only" in line for line in lines)


def test_a_job_runner_that_fails_to_start_does_not_leave_the_gateway_open(store, monkeypatch):
    # bug: recover/start raising after the gateway is listening, so the port stays bound and the lock is held
    import asyncio

    class Broken(Spy):
        def start(self):
            raise RuntimeError("cannot recover")

    closed = []
    real_close = runner.Gateway.close

    async def close(self):
        closed.append(1)
        await real_close(self)

    monkeypatch.setattr(runner, "JobRunner", Broken)
    monkeypatch.setattr(runner.Gateway, "close", close)
    ShareSettings(store).set_jobs(True)
    with pytest.raises(RuntimeError, match="cannot recover"):
        asyncio.run(runner._run(store, [], 0, "127.0.0.1", lambda _l: None, "/opt/dock"))
    assert closed == [1]
