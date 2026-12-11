"""Fixtures for the job-resume tests: a Runs store under tmp_path and a failed run with real folders."""

from types import SimpleNamespace

import pytest
from hostkit import flow
from hostkit.flow import Flow, Step
from hostkit.flowruns import Runs
from hostkit.mesh import identity as ident
from hostkit.mesh.jobs import JobStore
from hostkit.store import Store
from jobdata import INSTALLED
from jobrig import Rig

FLOW = Flow({}, (Step("p.a", "one"), Step("p.b", "two"), Step("p.c", "three")))
FLOW_TEXT = flow.to_toml(FLOW)


@pytest.fixture
def runs(tmp_path):
    return Runs(tmp_path / "home")


@pytest.fixture
def failed(runs, tmp_path):
    """A run that finished steps 1 and 2 and failed at step 3 (lock released): its name, folders and the arguments
    `Runs.resumable` takes for it."""
    work, lock = runs.new()
    lock.release()
    out = tmp_path / "out"
    out.mkdir()
    runs.begin(
        work.name, label="f", kind="run", flow_text=FLOW_TEXT, params={"a": 1}, in_dir=None, out_dir=str(out),
        in_source="current folder", out_source="current folder", start_dir=str(out), keep=False,
    )  # fmt: skip
    runs.step_done(work.name, 1, {})
    runs.step_done(work.name, 2, {})
    runs.finish(work.name, "failed", 3, "boom")
    return SimpleNamespace(
        name=work.name,
        work=work,
        out=out,
        args=dict(flow_text=FLOW_TEXT, params={"a": 1}, in_dir=None, out_dir=str(out)),
    )


# the peer side: a job store with a fake clock, and machines on loopback with real TLS --------------------------------


class Clock:
    def __init__(self, now: float = 1_000_000.0):
        self.now = now

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def jobstore(tmp_path, clock):
    return JobStore(tmp_path / "jobs", installed=lambda: dict(INSTALLED), clock=clock)


@pytest.fixture
def make_machine(tmp_path):
    def make(name: str):
        s = Store(tmp_path / name, notice=lambda _m: None)
        return s, ident.load_or_create(s, name=name)

    return make


@pytest.fixture
def rig(make_machine):
    r = Rig(make_machine)
    yield r
    r.close()
