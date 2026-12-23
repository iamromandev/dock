"""The peer's job runner: a retried flow job resumes its run, or starts over under a new run name."""

import os

import pytest
from hostkit import flow
from hostkit.flow import Flow, Step
from hostkit.flowruns import NAME, new_name
from hostkit.mesh.jobs import JobRunner, JobStore

from jobdata import INSTALLED, OWNER, PLUGIN, install_plugin, queue_job, request, wait_for

FLOW_TEXT = flow.to_toml(Flow({}, (Step("p.a", "one"),)))


class Spawn:
    """A fake `spawn` that records the argv and the extra environment of each call and fails or succeeds as told."""

    def __init__(self, code=1):
        self.calls, self.code = [], code

    def __call__(self, argv, cwd, log, on_start, **kw):
        self.calls.append((argv, kw))
        on_start(os.getpid(), None)
        return self.code


class Rig:
    def __init__(self, tmp_path, **runner):
        self.gone: list[str] = []
        self.checks: list[tuple] = []
        self.answer = (3, None)
        self.installed = dict(INSTALLED)
        self.js = JobStore(
            tmp_path / "jobs", installed=lambda: dict(self.installed), forget_run=self.gone.append
        )
        self.spawn = Spawn()
        self.options = {"grants_for": lambda path: [], "run_check": self.run_check, **runner}

    def run_check(self, *args):
        self.checks.append(args)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer

    def failed_flow(self, run):
        n = self.js.create(
            OWNER, request([], kind="flow", args=["a=1"], flow=FLOW_TEXT, grants=[], has_in=False)
        )
        self.js.start(n, OWNER)
        self.js.claim_next()
        self.js.finish(n, 1, "exit 1")
        self.js._update(n, run=run)
        return n

    def go(self, n, fresh=False, spawn=None):
        """Retry job `n` and run it once; the spawn calls made so far."""
        self.js.retry(n, OWNER, fresh)
        self.spawn = spawn or Spawn(code=0)
        runner = JobRunner(self.js, "/bin/dock", spawn=self.spawn, poll=0.05, **self.options)
        runner.start()
        try:
            wait_for(lambda: (self.js.get(n, OWNER) or {}).get("status") in ("done", "failed"))
        finally:
            runner.stop()
        return self.js._load(n)


@pytest.fixture
def rig(tmp_path):
    return Rig(tmp_path)


def test_a_retried_flow_job_resumes_its_run_with_the_check_given_what_the_child_would_see(rig):
    # bug: the retry runs `flow run` again from step 1, or the check is not given the flow, params and folders the
    # job's own child would use, so a resume is decided on the wrong data
    run = new_name()
    n = rig.failed_flow(run)
    rec = rig.go(n)
    d = rig.js.dir(n)
    assert rec["status"] == "done"
    assert rig.spawn.calls == [(["/bin/dock", "flow", "resume", "--yes", run], {"env_extra": {"DOCK_PEER_JOB": "1"}})]
    assert rig.checks == [(str(d / "flow.toml"), ["a=1"], str(d / "out"), str(d / "out"), run)]
    assert (rec["run"], rec["resume"], rig.gone) == (run, True, [])


@pytest.mark.parametrize(
    "why, text",
    [("unpaired", "no longer paired"), ("plugin changed", "is now 2.0"), ("grants changed", "grants differ")],
)
def test_a_retried_job_is_refused_for_the_same_reasons_as_a_first_run_before_any_resume(rig, why, text):
    # bug: the resume path skips the pairing, plugin-version and grants checks a first run goes through (AC11)
    n = rig.failed_flow(new_name())
    if why == "unpaired":
        rig.options["is_paired"] = lambda fp: False
    elif why == "plugin changed":
        rig.installed[PLUGIN] = "2.0"
    else:
        rig.options["grants_for"] = lambda path: ["p 1 perm:network"]
    rec = rig.go(n)
    assert rec["status"] == "failed" and rig.spawn.calls == [] and rig.checks == []
    assert text in rec["error"]


@pytest.mark.parametrize(
    "answer, fresh, line",
    [
        ((None, "its run is gone"), False, "starting over: its run is gone"),
        (OSError("boom"), False, "starting over: the flow cannot be checked here"),
        (None, False, "starting over: this machine cannot check runs"),  # a runner wired without a check
        ((3, None), True, None),  # --fresh: no check, nothing to say
    ],
)
def test_a_job_that_starts_over_runs_a_new_run_and_drops_the_old_one(tmp_path, answer, fresh, line):
    # bug: a retry that cannot resume keeps the old run (so the child cannot create it) or leaves it behind for
    # good, does not say why, or lets a check that raises fail the job
    rig = Rig(tmp_path, **({"run_check": None} if answer is None else {}))
    rig.answer = answer
    old = new_name()
    n = rig.failed_flow(old)
    rec = rig.go(n, fresh)
    ((argv, kw),) = rig.spawn.calls
    d = rig.js.dir(n)
    assert argv == [
        "/bin/dock",
        "--in",
        str(d / "out"),
        "--out",
        str(d / "out"),
        "flow",
        "run",
        str(d / "flow.toml"),
        "--yes",
        "a=1",
    ]
    new = kw["env_extra"]["DOCK_RUN_NAME"]
    assert NAME.fullmatch(new) and new != old and (rec["run"], rec["resume"], rig.gone) == (new, False, [old])
    text = (d / "log").read_text()
    assert (line in text) if line else ("starting over" not in text)
    assert rec["status"] == "done"


def test_a_first_run_gets_a_run_name_for_a_flow_job_only(rig):
    # bug: the child picks its own run name so the job never knows which run to resume; or a command job is given
    # a name it does not use
    flow_job = rig.js.create(
        OWNER, request([], kind="flow", args=[], flow=FLOW_TEXT, grants=[], has_in=False)
    )
    rig.js.start(flow_job, OWNER)
    command = queue_job(rig.js)
    runner = JobRunner(rig.js, "/bin/dock", spawn=(spawn := Spawn(code=0)), poll=0.05, **rig.options)
    runner.start()
    try:
        wait_for(lambda: rig.js._load(command)["status"] == "done")
    finally:
        runner.stop()
    by_kind = {("flow" if "flow" in argv else "command"): kw for argv, kw in spawn.calls}
    name = by_kind["flow"]["env_extra"]["DOCK_RUN_NAME"]
    assert NAME.fullmatch(name) and rig.js._load(flow_job)["run"] == name and (
        by_kind["command"] == {"env_extra": {"DOCK_PEER_JOB": "1"}}
    )
    assert rig.checks == []


def test_a_job_whose_run_name_cannot_be_stored_fails_without_starting_a_child(rig, monkeypatch):
    # bug: the child runs under a name the job does not record, so no retry can ever find its run
    n = rig.failed_flow(None)

    def broken(n, name):
        raise OSError("disk full")

    monkeypatch.setattr(rig.js, "set_run", broken)
    rec = rig.go(n)
    assert rec["status"] == "failed" and rig.spawn.calls == [] and "disk full" in rec["error"]


@pytest.mark.parametrize(
    "args, result",
    [
        (["topic=x"], (2, None)),
        (["topic=y"], (None, "its run was for a different flow")),
        (["nope"], (None, "the flow cannot be checked here")),
        (["topic=x", "topic=x"], (None, "the flow cannot be checked here")),
        (["other=1"], (None, "the flow cannot be checked here")),
    ],
)
def test_the_gateways_run_check_compares_the_run_with_the_flow_params_and_folders_of_the_job(
    tmp_path, args, result
):
    # bug: a run recorded for other params, or a hostile argument, is judged resumable (or raises) on the peer
    from hostkit.flowruns import Runs
    from hostkit.mesh.runner import _run_check
    from hostkit.store import Store

    store = Store(tmp_path / "home", notice=lambda _m: None)
    f = Flow({"topic": {"type": "string", "required": True}}, (Step("p.a", "one"), Step("p.b", "two")))
    path = tmp_path / "flow.toml"
    path.write_text(flow.to_toml(f))
    folder = tmp_path / "job" / "out"
    folder.mkdir(parents=True)
    runs = Runs(store.home)
    work, lock = runs.new()
    lock.release()
    runs.begin(
        work.name, label="f", kind="run", flow_text=flow.to_toml(flow.load_toml(path)), params={"topic": "x"},
        in_dir=str(folder), out_dir=str(folder), in_source="--in", out_source="--out", start_dir=str(folder),
        keep=False,
    )  # fmt: skip
    runs.step_done(work.name, 1, {})
    runs.finish(work.name, "failed", 2, "x")
    got = _run_check(store)(str(path), args, str(folder), str(folder), work.name)
    assert got == result
    assert _run_check(store)(str(tmp_path / "missing.toml"), args, str(folder), str(folder), work.name) == (
        None, "the flow cannot be checked here",
    )  # fmt: skip


def test_the_gateway_wires_run_deletion_into_the_job_store_and_the_check_into_the_runner(tmp_path):
    # bug: dropping `forget_run` or `run_check` from the gateway's wiring changes nothing a test sees, so removed
    # jobs leave runs behind and retries never resume on a real machine
    from hostkit.flowruns import Runs
    from hostkit.mesh.runner import _job_runner, _lazy_jobs
    from hostkit.store import Store

    store = Store(tmp_path / "home", notice=lambda _m: None)
    install_plugin(store)
    js = _lazy_jobs(store, lambda _l: None).opened()
    runs = Runs(store.home)
    work, lock = runs.new()
    lock.release()
    n = js.create(OWNER, request([], kind="flow", args=[], flow=FLOW_TEXT, grants=[], has_in=False))
    js.start(n, OWNER)
    js.claim_next()
    js.finish(n, 1, "x")
    js._update(n, run=work.name)
    js.remove(n, OWNER)
    assert not work.exists() and not runs.record_path(work.name).exists()
    runner = _job_runner(store, js, "/bin/dock", lambda _l: None)
    assert runner.run_check is not None
    assert runner.run_check(str(tmp_path / "none.toml"), [], "/i", "/o", work.name) == (
        None,
        "the flow cannot be checked here",
    )
