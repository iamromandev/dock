"""`dock flow run` creates its run under the name the parent put in DOCK_RUN_NAME."""

import os

import pytest
from conftest import FAIL, Scripted, writes
from hostkit import flowruns
from hostkit.flowruns import Runs, new_name


def test_flow_run_uses_pops_and_validates_the_picked_run_name(env, monkeypatch):
    # bug: the run is made under another name (the parent's record points at nothing), the variable is left for
    # a plugin or a later command to inherit, or a bad or taken name falls back to a random one
    name = new_name()
    monkeypatch.setenv("DOCK_RUN_NAME", name)
    code, _, err = env.flow(["run", str(env.file), "--yes"], Scripted(writes(1), writes(2), FAIL))
    assert code == 1 and f"resume with: dock flow resume {name}" in err
    assert "DOCK_RUN_NAME" not in os.environ
    assert Runs(env.home).load(name).status == "failed"

    for bad in ("../../x", "x" * 300, "20260101T000000Z-ZZZZZZZZ", name):  # not a name, then a taken one
        monkeypatch.setenv("DOCK_RUN_NAME", bad)
        before = sorted(p.name for p in (env.home / "flows").iterdir())
        runner = Scripted()
        code, _, err = env.flow(["run", str(env.file), "--yes"], runner)
        assert code == 1 and "cannot be used" in err and runner.calls == []
        assert sorted(p.name for p in (env.home / "flows").iterdir()) == before  # no other run was made
        assert "\x1b" not in err and "DOCK_RUN_NAME" not in os.environ


def test_the_run_name_is_only_for_flow_run(env, monkeypatch):
    # bug: `dock flow check` or an empty variable breaks commands that never make a run; another command pops it
    monkeypatch.setenv("DOCK_RUN_NAME", "junk")
    assert env.flow(["check", str(env.file)])[0] == 0 and os.environ["DOCK_RUN_NAME"] == "junk"
    monkeypatch.setenv("DOCK_RUN_NAME", "")  # exported but empty: the same as unset
    assert env.flow(["run", str(env.file), "--yes"], Scripted(writes(1), writes(2), FAIL))[0] == 1
    assert len(flowruns.Runs(env.home).list()) == 1


@pytest.mark.parametrize("sub", ["resume", "list"])
def test_other_flow_commands_leave_the_variable_alone(env, monkeypatch, sub):
    # bug: resume honours or pops the name, so a retry's child could be redirected to another run
    monkeypatch.setenv("DOCK_RUN_NAME", new_name())
    env.flow([sub])
    assert "DOCK_RUN_NAME" in os.environ
