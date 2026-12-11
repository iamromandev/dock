"""Fixtures for the flow run record tests: a Runs store under tmp_path and a started run with real folders."""

from types import SimpleNamespace

import pytest
from hostkit import flow
from hostkit.flow import Flow, Step
from hostkit.flowruns import Runs

FLOW = Flow(
    {"topic": {"type": "string", "required": True}}, (Step("p.a", "one", {"t": "{params.topic}"}),) * 3
)


def _begin(runs, name, out, **over):
    args = dict(
        label="story.flow.toml topic=x", kind="run", flow_text=flow.to_toml(FLOW), params={"topic": "x"},
        in_dir=None, out_dir=str(out), in_source="current folder", out_source="current folder",
        start_dir=str(out), keep=False,
    )  # fmt: skip
    runs.begin(name, **{**args, **over})


@pytest.fixture
def runs(tmp_path):
    return Runs(tmp_path / "home")


@pytest.fixture
def run(runs, tmp_path):
    """A recorded run (status running, lock released): its name, work folder, out folder and the store."""
    work, lock = runs.new()
    lock.release()
    out = tmp_path / "out"
    out.mkdir()
    _begin(runs, work.name, out)
    return SimpleNamespace(
        runs=runs,
        name=work.name,
        work=work,
        out=out,
        begin=lambda **over: _begin(runs, work.name, out, **over),
    )
