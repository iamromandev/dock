"""Runs.new(name=), new_name, resumable and discard."""

import os

import pytest
from hostkit import flow
from hostkit.flow import Flow, Step
from hostkit.flowruns import NAME, RunError, new_name


def test_new_name_has_the_run_format_and_new_uses_a_picked_name(runs):
    # bug: a picked name is ignored (the child's run is not the one the parent recorded), or one that is invalid or
    # already used is accepted and overwrites an existing run
    assert NAME.fullmatch(new_name()) and new_name() != new_name()
    name = new_name()
    work, lock = runs.new(name)
    assert work.name == name and work.is_dir() and runs.lock_path(name).exists()
    lock.release()
    for bad in (name, "../x", "20260101T000000Z-ZZZZZZZZ"):  # taken, not a name
        with pytest.raises(RunError):
            runs.new(bad)
    other = new_name()
    runs.root.joinpath(f"{other}.run.json").write_text("{}")  # only a record is there
    with pytest.raises(RunError):
        runs.new(other)


def test_resumable_gives_the_first_step_to_run(runs, failed):
    # bug: the step number is 0-based or counts the failed step as done
    assert runs.resumable(failed.name, **failed.args) == (3, None)
    (failed.out / "x").write_text("x")
    runs.reopen(failed.name, 2, False)  # record says "running", lock free: a dead process, resumable
    assert runs.resumable(failed.name, **failed.args) == (2, None)
    runs.finish(failed.name, "interrupted")
    assert runs.resumable(failed.name, **failed.args) == (2, None)  # an interrupted run is resumable too


def _other_flow():
    return flow.to_toml(Flow({}, (Step("p.a", "one"),)))


@pytest.mark.parametrize(
    "change, reason",
    [
        ({"flow_text": _other_flow()}, "its run was for a different flow"),
        ({"params": {"a": 2}}, "its run was for a different flow"),
        ({"in_dir": "/somewhere"}, "its run used other folders"),
        ({"out_dir": "/somewhere/else"}, "its run used other folders"),
    ],
)
def test_resumable_refuses_a_run_that_is_not_the_jobs(runs, failed, change, reason):
    # bug: a run of another flow, other params or other folders is resumed for this job
    assert runs.resumable(failed.name, **{**failed.args, **change}) == (None, reason)


def test_resumable_refuses_a_run_in_a_bad_state_without_raising(runs, failed, tmp_path):
    # bug: a held, finished, deleted, corrupt, symlinked or badly named run is resumed, raises, or the probe makes a
    # lock file
    held = runs.claim(failed.name)
    assert held is not None
    assert runs.resumable(failed.name, **failed.args) == (None, "its run is still running")
    held.release()

    lock = runs.lock_path(failed.name)
    lock.unlink()
    assert runs.resumable(failed.name, **failed.args) == (3, None)
    assert not lock.exists()  # a probe never creates a lock file

    assert runs.resumable(new_name(), **failed.args) == (None, "its run is gone")
    for bad in ("../x", "", "x" * 5000):
        assert runs.resumable(bad, **failed.args) == (None, "its run is unreadable")

    target = tmp_path / "elsewhere"
    target.mkdir()
    real = failed.work.rename(failed.work.with_name("moved"))
    failed.work.symlink_to(target)
    assert runs.resumable(failed.name, **failed.args) == (None, "its run is unreadable")
    failed.work.unlink()
    real.rename(failed.work)

    rec = runs.record_path(failed.name)
    good = rec.read_bytes()
    rec.write_bytes(b"{not json")
    assert runs.resumable(failed.name, **failed.args) == (None, "its run is unreadable")
    rec.write_bytes(good)

    runs.finish(failed.name, "done")
    assert runs.resumable(failed.name, **failed.args) == (None, "its run already finished")
    runs.finish(failed.name, "failed", 3, "x")
    runs.step_done(failed.name, 3, {})  # every step has finished: nothing is left to run
    assert runs.resumable(failed.name, **failed.args) == (None, "its run already finished")


def test_resumable_goes_back_to_a_step_whose_file_changed(runs, failed):
    # bug: a step whose recorded output file is gone is reused, so a resumed job reads a file that is not there
    runs.reopen(failed.name, 1, False)
    f = failed.out / "a.txt"
    f.write_text("1")
    runs.step_done(failed.name, 1, {"files": [str(f)]})
    runs.finish(failed.name, "failed", 2, "x")
    assert runs.resumable(failed.name, **failed.args) == (2, None)
    f.unlink()
    assert runs.resumable(failed.name, **failed.args) == (1, None)


def test_discard_deletes_a_run_and_never_raises(runs, failed, tmp_path):
    # bug: discard deletes a run another process holds, follows a symlinked folder, or raises on a missing run
    assert runs.discard("../x") is False and runs.discard(new_name()) is False
    held = runs.claim(failed.name)
    assert held is not None and runs.discard(failed.name) is False and failed.work.is_dir()
    held.release()
    assert runs.discard(failed.name) is True
    assert not failed.work.exists() and not runs.record_path(failed.name).exists()

    name = new_name()
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "keep").write_text("x")
    runs.root.mkdir(parents=True, exist_ok=True)
    os.symlink(victim, runs.work(name))
    assert runs.discard(name) is False and (victim / "keep").exists()
