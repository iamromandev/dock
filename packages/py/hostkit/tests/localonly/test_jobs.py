"""A paired machine's job never runs a plugin whose server is `local_only`, whatever the job says it needs. The job
store and the runner are the ones the gateway wires for a real dock home; only the child process is faked."""

import os
import sys

import pytest
from hostkit import flow
from hostkit.flow import Flow, Step
from hostkit.flowruns import new_name
from hostkit.manifest import ManifestError
from hostkit.mesh import identity as ident
from hostkit.mesh.jobs import JobRefused
from hostkit.mesh.peers import Peer, Peers
from hostkit.mesh.runner import _job_runner, _lazy_jobs
from hostkit.mesh.share import ShareSettings

from jobdata import request, wait_for

HELPER, OTHER = "dev.dock.helper", "dev.dock.other"
REASON = f"plugin {HELPER} only runs on its own machine"
USES = f"plugin {OTHER} uses {HELPER}, which only runs on its own machine"


class Host:
    """This machine with job sharing on and one paired sender; `run` runs the queued job `n` and returns its record."""

    def __init__(self, store, sender):
        self.store, self.owner, self.spawned = store, sender.fingerprint, []
        Peers(store).add(
            Peer(
                name="sender",
                fingerprint=sender.fingerprint,
                address="127.0.0.1",
                port=0,
                proto=1,
                cert_pem=sender.cert_pem.decode(),
            )
        )
        ShareSettings(store).set_jobs(True)
        self.js = _lazy_jobs(store, lambda _l: None).opened()

    def command(self, plugin: str) -> dict:
        return request(args=[f"{plugin}:go"], needs=[[plugin, "1.0"]])

    def flow(self, *plugins: str, needs: tuple[str, ...]) -> dict:
        """A flow job with a step for each of `plugins`, approved with this machine's own grants for them."""
        f = Flow({}, tuple(Step(p, "go") for p in plugins))
        return request(
            kind="flow",
            args=[],
            flow=flow.to_toml(f),
            grants=flow.grants_summary(f, self.store),
            needs=[[p, "1.0"] for p in needs],
        )

    def send(self, req: dict) -> int:
        n = self.js.create(self.owner, req)
        self.js.start(n, self.owner)
        return n

    def run(self, n: int) -> dict:
        def spawn(argv, cwd, log, on_start, **kw):
            self.spawned.append(argv)
            on_start(os.getpid(), None)
            return 0

        runner = _job_runner(self.store, self.js, "/bin/dock", lambda _l: None)
        runner.spawn, runner.poll = spawn, 0.05
        runner.start()
        try:
            return wait_for(lambda: (r := self.js._load(n)) and r["status"] in ("done", "failed") and r)
        finally:
            runner.stop()


@pytest.fixture
def host(store, tmp_path):
    from hostkit.store import Store

    return Host(store, ident.load_or_create(Store(tmp_path / "sender", notice=lambda _m: None), name="sender"))


def test_a_job_that_lists_a_local_only_plugin_is_refused_when_it_is_sent(host, install):
    # bug: a peer's command or flow for the helper is taken, or the check before sending says it would be
    install("helper", local_only=True)
    install("other")
    for req in (host.command(HELPER), host.flow(OTHER, HELPER, needs=(OTHER, HELPER))):
        with pytest.raises(JobRefused, match=REASON):
            host.js.create(host.owner, req)
        with pytest.raises(JobRefused, match=REASON):
            host.js.precheck(host.owner, req["needs"], 0, 0)


def test_a_job_for_a_plugin_that_uses_a_local_only_server_is_refused_when_sent_and_before_it_starts(host, install):
    # bug: the peer reaches the helper through another plugin's `uses_servers`, for which dock would start it
    install("helper")
    install("other", uses=("helper",))
    install("third")
    listed = host.command(OTHER)
    taken = [host.send(listed), host.send(host.flow("dev.dock.third", OTHER, needs=("dev.dock.third",)))]
    install("helper", local_only=True)
    with pytest.raises(JobRefused, match=USES):
        host.js.create(host.owner, listed)
    host.run(taken[-1])  # oldest first: both have ended
    assert [(host.js._load(n)["status"], host.js._load(n)["error"]) for n in taken] == [("failed", USES)] * 2
    assert host.spawned == []


def test_a_job_is_refused_while_a_plugin_it_runs_cannot_be_loaded(host, install, monkeypatch):
    # bug: during the folder swap of a reinstall the plugin does not load, so it counts as not local_only
    install("helper", local_only=True)
    install("other")
    n = host.send(host.flow(OTHER, HELPER, needs=(OTHER,)))
    real, swapping = host.store.get, [True]

    def get(pid, *a, **kw):
        if pid == HELPER and swapping:  # only the first look falls in the swap
            swapping.clear()
            raise ManifestError("no plugin.toml")
        return real(pid, *a, **kw)

    monkeypatch.setattr(host.store, "get", get)
    rec = host.run(n)
    assert (rec["status"], rec["error"]) == ("failed", f"plugin {HELPER} cannot be loaded here now")
    assert host.spawned == []


@pytest.mark.parametrize("kind", ["command", "flow", "resumed flow"])
def test_the_child_of_every_job_is_told_it_runs_for_a_paired_machine(host, install, tmp_path, monkeypatch, kind):
    # bug: one way to start a job lacks the marker, so its session does not refuse a plugin that became local_only
    monkeypatch.delenv("DOCK_PEER_JOB", raising=False)
    install("other")
    n = host.send(host.command(OTHER) if kind == "command" else host.flow(OTHER, needs=(OTHER,)))
    if kind == "resumed flow":
        host.js._update(n, run=new_name(), resume=True)
    exe = tmp_path / "fake-dock"
    exe.write_text(
        f"#!{sys.executable}\nimport os, sys\nprint(os.environ.get('DOCK_PEER_JOB'), 'resume' in sys.argv)\n"
    )
    exe.chmod(0o700)
    runner = _job_runner(host.store, host.js, str(exe), lambda _l: None)
    runner.poll, runner.run_check = 0.05, lambda *_a: (1, None)
    runner.start()
    try:
        wait_for(lambda: host.js._load(n)["status"] in ("done", "failed"))
    finally:
        runner.stop()
    assert (host.js.dir(n) / "log").read_text() == f"1 {kind == 'resumed flow'}\n"


def test_a_flow_that_hides_its_local_only_step_fails_before_anything_starts(host, install):
    # bug: only the sender's own list of needed plugins is checked, so leaving the plugin out runs it
    install("helper", local_only=True)
    install("other")
    rec = host.run(host.send(host.flow(OTHER, HELPER, needs=(OTHER,))))
    assert (rec["status"], rec["error"], host.spawned) == ("failed", REASON, [])


def test_jobs_for_other_plugins_still_run_beside_a_local_only_one(host, install):
    # bug: one local_only plugin on the machine makes it refuse every job, or every plugin with a server
    install("helper", local_only=True)
    install("other")
    for req in (host.command(OTHER), host.flow(OTHER, needs=(OTHER,))):
        assert host.run(host.send(req))["status"] == "done"
    assert len(host.spawned) == 2


@pytest.mark.parametrize("kind", ["command", "listed flow", "hidden flow"])
def test_a_job_taken_before_the_plugin_became_local_only_neither_runs_nor_resumes_after_it(host, install, kind):
    # bug: the check is made only when a job arrives, so a queued job, a retry or a resumed flow run gets through
    install("helper")
    install("other")
    n = host.send(
        host.command(HELPER)
        if kind == "command"
        else host.flow(OTHER, HELPER, needs=(OTHER, HELPER) if kind == "listed flow" else (OTHER,))
    )
    install("helper", local_only=True)
    rec = host.run(n)
    assert (rec["status"], rec["error"]) == ("failed", REASON)
    if kind != "command":
        host.js._update(n, run=new_name())  # it had run once and kept a flow run to resume
    assert host.js.retry(n, host.owner, False) == ("command" if kind == "command" else "resume")
    rec = host.run(n)
    assert (rec["status"], rec["error"], rec["retries"], host.spawned) == ("failed", REASON, 1, [])
