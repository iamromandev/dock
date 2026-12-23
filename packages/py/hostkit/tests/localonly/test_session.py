"""A session never runs a `local_only` plugin for a paired machine's job, and never sends its server's traffic to one.
What would start something (a server, a container, a forwarder) is recorded instead."""

from unittest import mock

import pytest
from hostkit import isolation, server
from hostkit.lifecycle import Session
from hostkit.mesh import forward
from hostkit.mesh.peers import Peer, Peers
from hostkit.mesh.routes import AutoRoutes, Routes
from hostkit.mesh.wire import MeshError

from test_lifecycle_seams import RecordingUI


@pytest.fixture
def run(store, monkeypatch):
    """run(plugin id) invokes its command in a new session: (exit code, warnings, what was started)."""
    monkeypatch.delenv("DOCK_PEER_JOB", raising=False)

    def go(plugin_id: str):
        events, started = [], []
        proc = mock.Mock(handlers={})
        proc.wait_for.return_value = {"exit_code": 0}

        def start(self, m, ui, **kw):
            started.append(f"container {m.id}")
            return proc

        with (
            mock.patch.object(Session, "start", start),
            mock.patch.object(server, "ensure", side_effect=lambda s, m, *a, **k: started.append(f"server {m.id}")),
            mock.patch.object(forward, "ensure_forward", side_effect=lambda *a, **k: started.append("forward")),
            mock.patch.object(forward, "choose", side_effect=lambda *a, **k: started.append("choose")),
        ):
            session = Session(store, lambda pid: RecordingUI(pid, events))
            result = session.invoke_inputs(store.get(plugin_id), plugin_id.rsplit(".", 1)[-1], None)
        return result["exit_code"], [e[2] for e in events if e[1] == "warn"], started

    return go


def test_a_local_only_plugin_and_one_that_uses_it_run_as_usual_for_the_user_of_this_machine(run, install):
    # bug: the rule for paired machines also stops the user's own (or scheduled) runs
    helper = install("helper", local_only=True)
    user = install("user", uses=("helper",))
    assert run(helper) == (0, [], [f"server {helper}", f"container {helper}"])
    assert run(user) == (0, [], [f"server {helper}", f"server {user}", f"container {user}"])


def test_a_paired_machines_job_starts_nothing_for_a_local_only_plugin_or_one_that_uses_it(
    run, install, monkeypatch
):
    # bug: a plugin that became local_only after the job's own check (during an earlier step of the flow) still runs,
    # or the servers listed before the refused one are started first
    helper = install("helper", local_only=True)
    plain = install("plain")
    user = install("user", uses=("plain", "helper"))
    monkeypatch.setenv("DOCK_PEER_JOB", "1")
    assert run(helper) == (1, [f"plugin {helper} only runs on its own machine"], [])
    assert run(user) == (1, [f"plugin {user} uses {helper}, which only runs on its own machine"], [])
    assert run(plain) == (0, [], [f"server {plain}", f"container {plain}"])


def test_a_paired_machines_job_cannot_start_a_local_only_llm_through_llm_chat(store, install, monkeypatch):
    # bug: the llm of llm.chat is started by the broker, past the check made when a command runs
    llm = install("llm", local_only=True)
    monkeypatch.setenv("DOCK_PEER_JOB", "1")
    session = Session(store, lambda pid: RecordingUI(pid, []))
    with (
        mock.patch.object(isolation, "prepare") as prepare,
        pytest.raises(MeshError, match="only runs on its own machine"),
    ):
        session.start(store.get(llm), RecordingUI(llm, []), work_dir=None)
    prepare.assert_not_called()


@pytest.mark.parametrize("route", ["fixed", "auto"])
def test_a_route_never_sends_a_local_only_servers_traffic_to_a_peer(store, run, install, route):
    # bug: a route set before the plugin became local_only (or for another plugin of that name) still forwards, or it
    # is dropped without a word
    install("helper", local_only=True)
    user = install("user", uses=("helper",))
    Peers(store).add(Peer(name="mini", fingerprint="fp", address="127.0.0.1", port=1, proto=1))
    if route == "fixed":
        Routes(store).set("helper", "mini", "fp")
    else:
        AutoRoutes(store).set("helper")
    code, warnings, started = run(user)
    assert (code, started) == (1, [])
    assert len(warnings) == 1
    assert "'helper' only works on this machine (its plugin sets local_only)" in warnings[0]
    assert "dock mesh use helper --local" in warnings[0]
