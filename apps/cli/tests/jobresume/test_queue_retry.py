"""`dock queue retry` resumes a failed flow job from the step that broke, through the real queue runner with the child
process replaced by an in-process `dock flow`."""

import contextlib
import io
import json
import os
import sys
from dataclasses import replace
from pathlib import Path

import pytest
from conftest import FAIL, Scripted, cli_queue, writes
from hostkit import flowruns
from hostkit.queue import Queue
from src.commands import flow as cli_flow
from src.commands.queue import cmd_queue
from src.config import paths

EXE = "dock"
OK = {"exit_code": 0}


class Rig:
    """The queue CLI on a fake store, and a runner that does what the dock child would: `dock flow run|resume`
    through `cmd_flow`, with the run name from the environment the queue gave it."""

    def __init__(self, env, monkeypatch):
        self.env, self.monkeypatch = env, monkeypatch
        self.store = env.store
        self.store.dirs = paths.Dirs(None, env.out, "current folder", "current folder", env.out)
        self.q = Queue(env.home)
        self.scripts: list[Scripted] = []
        self.calls: list[tuple[list[str], dict | None]] = []
        self.real = False  # resolve the folders as a real `dock` does, not from the flags alone

    def cli(self, *args, **kw):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cmd_queue(self.store, list(args), **kw)
        return code, out.getvalue(), err.getvalue()

    def runner(self, argv, cwd, emit, on_start, **kw):
        self.calls.append((argv, kw.get("env")))
        at = argv.index("flow")
        flags = dict(zip(argv[1:at:2], argv[2:at:2], strict=False))
        for key, value in (kw.get("env") or {}).items():
            self.monkeypatch.setenv(key, value)
        if self.real:
            self.store.dirs = paths.resolve(self.store, flags.get("--in"), flags.get("--out"), cwd=Path(cwd))
        else:
            self.store.dirs = paths.Dirs(
                Path(flags["--in"]) if "--in" in flags else None,
                Path(flags.get("--out", cwd)),
                "--in" if "--in" in flags else "current folder",
                "--out" if "--out" in flags else "current folder",
                Path(cwd),
            )
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = cli_flow.cmd_flow(
                self.store, argv[at + 1 :], runner=self.scripts.pop(0), interactive=False, cwd=Path(cwd)
            )
        for line in err.getvalue().splitlines(keepends=True):
            emit(line)
        return code

    def work(self, *scripts, **kw):
        self.scripts += scripts
        return self.cli("run", runner=self.runner, exe=EXE, **kw)

    def add(self):
        return self.cli("add", "--yes", "flow", "run", str(self.env.file))

    def failed_job(self):
        """Job 1 added and run to a failure at step 3; the script it used."""
        assert self.add()[0] == 0
        first = Scripted(writes(1), writes(2), FAIL)
        assert self.work(first)[0] == 0
        job = self.q.jobs()[0]
        assert (job.status, job.run is not None) == ("failed", True)
        return job

    def runs(self):
        return flowruns.Runs(self.env.home)


@pytest.fixture
def rig(env, monkeypatch):
    return Rig(env, monkeypatch)


def test_retry_resumes_at_the_failed_step_and_resumes_again_after_failing_again(rig):
    # bug: the retry runs steps 1-2 again, the run name the child used is not the one the job stored, the marker
    # shows on the wrong job, or a second failure loses the run so the next retry starts over (AC1, AC5, AC6)
    old = rig.failed_job()
    argv, env = rig.calls[0]
    assert argv[-4:-1] == ["flow", "run", "--yes"] and env == {"DOCK_RUN_NAME": old.run}
    assert (rig.env.home / "flows" / old.run).is_dir()

    code, out, _ = rig.cli("retry", "1")
    assert (code, out) == (0, f"queued 2: flow run {rig.env.file} (resume from step 3)\n")
    listed = rig.cli("list")[1].splitlines()
    assert "(resume from" not in listed[0] and listed[1].endswith(
        f"flow run {rig.env.file} (resume from step 3)"
    )
    second = Scripted(FAIL)  # step 3 fails again: only that one call is made
    code, out, _ = rig.work(second)
    assert code == 0 and "== job 2: " in out and out.count("(resume from step 3)") == 1
    assert [c[1] for c in second.calls] == ["unzip"]
    argv, env = rig.calls[1]
    assert argv == [EXE, "flow", "resume", "--yes", old.run] and env is None
    two = rig.q.jobs()[1]
    assert (two.status, two.run, two.resume) == ("failed", old.run, True)
    assert "(resume from step 3)" in rig.cli("list")[1].splitlines()[1]

    assert rig.cli("retry", "2")[1].endswith("(resume from step 3)\n")  # failed again at step 3: resumes at 3
    third = Scripted(OK)
    assert (
        rig.work(third)[0] == 0
        and rig.q.jobs()[2].status == "done"
        and [c[1] for c in third.calls] == ["unzip"]
    )


def test_retry_fresh_runs_every_step_under_a_new_run(rig):
    # bug: --fresh still resumes, or reuses the old run name so the new run collides with the kept one (AC2)
    old = rig.failed_job()
    code, out, _ = rig.cli("retry", "--fresh", "1")
    assert (code, "resume" in out) == (0, False)
    fresh = Scripted(writes(1), writes(2), OK)
    assert rig.work(fresh)[0] == 0 and [c[1] for c in fresh.calls] == ["dm", "dm", "unzip"]
    argv, env = rig.calls[1]
    assert argv[-4:-1] == ["flow", "run", "--yes"] and env is not None and env["DOCK_RUN_NAME"] != old.run
    assert rig.q.jobs()[1].status == "done" and "resume" not in rig.cli("list")[1]


@pytest.mark.parametrize("why", ["gone", "held", "other flow", "other folders"])
def test_retry_starts_over_with_the_reason_when_the_run_is_not_the_jobs(rig, why):
    # bug: a run that is deleted, running, for another flow or other folders is resumed, or the reason is not shown
    # (AC3)
    old = rig.failed_job()
    held = None
    runs = rig.runs()
    record = runs.record_path(old.run)
    raw = json.loads(record.read_text())
    if why == "gone":
        runs.remove(old.run)
    elif why == "held":
        held = runs.claim(old.run)
    elif why == "other flow":
        raw["flow"] = raw["flow"].replace("dm", "free")
        record.write_text(json.dumps(raw))
    else:
        raw["out_dir"] = str(rig.env.tmp / "elsewhere")
        record.write_text(json.dumps(raw))
    code, out, _ = rig.cli("retry", "1")
    if held:
        held.release()
    reason = {
        "gone": "its run is gone", "held": "its run is still running", "other flow": "its run was for a different flow",
        "other folders": "its run used other folders",
    }[why]  # fmt: skip
    assert code == 0 and out.splitlines() == [
        f"starting over: {reason}",
        f"queued 2: flow run {rig.env.file}",
    ]
    assert rig.q.jobs()[1].resume is False


@pytest.mark.parametrize("why", ["gone", "held", "other flow"])
def test_a_resumable_job_whose_run_changes_before_it_starts_starts_over_and_drops_the_old_run(rig, why):
    # bug: the check is made only at retry time, so a run deleted, held or swapped while the job waited makes
    # `flow resume` fail or resume something else (AC3 at job start); or the run the job gives up is orphaned once
    # the job that first failed on it is cleared
    old = rig.failed_job()
    assert "(resume from step 3)" in rig.cli("retry", "1")[1]
    assert rig.cli("clear")[1] == "cleared 1 job\n" and rig.runs().work(old.run).is_dir()  # job 2 keeps it
    runs, held = rig.runs(), None
    if why == "gone":
        runs.remove(old.run)
    elif why == "held":
        held = runs.claim(old.run)
    else:
        record = runs.record_path(old.run)
        record.write_text(record.read_text().replace("dev.dock.dm", "dev.dock.free"))
    fresh = Scripted(writes(1), writes(2), OK)
    code, out, _ = rig.work(fresh)
    if held:
        held.release()
    reason = {"gone": "its run is gone", "held": "its run is still running", "other flow": "different flow"}[
        why
    ]
    assert code == 0 and f"starting over: its run {'is' if why != 'other flow' else 'was for a'}" in out
    assert reason in out
    assert [c[1] for c in fresh.calls] == ["dm", "dm", "unzip"]
    argv, env = rig.calls[1]
    two = rig.q.jobs()[0]
    assert argv[-4:-1] == ["flow", "run", "--yes"] and env == {"DOCK_RUN_NAME": two.run}
    assert (two.status, two.resume, two.run != old.run) == ("done", False, True)
    assert "starting over: " in rig.q.log_path(2).read_text()
    assert "(resume from" not in out.split("starting over")[0]  # a job that starts over shows no marker
    assert runs.work(old.run).exists() is (why == "held")  # a held run cannot be deleted: it is left alone


@pytest.mark.parametrize("still_good", [True, False])
def test_a_job_left_running_by_a_dead_runner_resumes_its_interrupted_run_or_replaces_it(rig, still_good):
    # bug: a crashed runner's flow job starts over at step 1 even though its run could resume, or when it must start
    # over the interrupted run is left behind for good (scenario B)
    old = rig.failed_job()
    rig.q.update(1, status="running", pid=None)  # the runner died while it ran
    if not still_good:
        record = rig.runs().record_path(old.run)
        record.write_text(record.read_text().replace("dev.dock.dm", "dev.dock.free"))
    again = Scripted(OK) if still_good else Scripted(writes(1), writes(2), OK)
    assert rig.work(again)[0] == 0
    argv, _ = rig.calls[1]
    job = rig.q.jobs()[0]
    assert job.status == "done" and [c[1] for c in again.calls] == (
        ["unzip"] if still_good else ["dm", "dm", "unzip"]
    )
    assert (argv[-4:] == ["flow", "resume", "--yes", old.run]) is still_good
    assert (job.run == old.run) is still_good and not rig.runs().work(
        old.run
    ).exists()  # resumed, then deleted


def test_a_job_whose_run_name_cannot_be_saved_fails_without_starting_a_child(rig, monkeypatch):
    # bug: the child runs under a name the job does not record, so a retry can never find its run
    rig.add()

    def broken(self, job_id, name):
        raise OSError("disk full")

    monkeypatch.setattr(Queue, "set_run", broken)
    code, _, err = rig.work()
    job = rig.q.jobs()[0]
    assert code == 0 and rig.calls == [] and (job.status, job.exit) == ("failed", 1)
    assert "cannot save" in (job.error or "") and "cannot save" in err


def test_a_retry_resumes_when_the_run_was_recorded_through_the_real_folder_resolution(rig, monkeypatch):
    # bug: the job's folders (relative, through a symlink) never equal the realpaths a real `dock flow run` records,
    # so no retry in real use ever resumes
    real = rig.env.tmp / "real-out"
    real.mkdir()
    (rig.env.tmp / "link-out").symlink_to(real)
    monkeypatch.setattr(rig.store, "config", lambda: {}, raising=False)
    rig.real = True
    assert rig.add()[0] == 0
    rig.q.update(1, out_dir="../link-out")  # relative to the job's cwd, and through a symlink
    assert rig.work(Scripted(writes(1), writes(2), FAIL))[0] == 0
    old = rig.q.jobs()[0]
    assert rig.runs().load(old.run).out_dir == str(real.resolve())
    code, out, _ = rig.cli("retry", "1")
    assert (code, "starting over" in out, "(resume from step 3)" in out) == (0, False, True)


def test_a_resumable_job_whose_permissions_changed_fails_and_runs_nothing(rig):
    # bug: a resumed job skips the re-approval check that a first run goes through (AC4)
    rig.failed_job()
    assert "(resume from step 3)" in rig.cli("retry", "1")[1]
    dm = rig.store.by_id["dev.dock.dm"]
    rig.store.by_id["dev.dock.dm"] = replace(dm, permissions=[*dm.permissions, "fs:write:cwd"])
    code, _, err = rig.work()
    two = rig.q.jobs()[1]
    assert code == 0 and (two.status, two.exit) == ("failed", 1) and "add it again" in (two.error or "")
    assert "add it again" in err and len(rig.calls) == 1  # only the first job's child ever ran


def test_clear_deletes_the_runs_of_cleared_jobs_but_not_one_a_queued_retry_uses(rig):
    # bug: runs of cleared jobs pile up forever, or the run a queued retry is about to resume is deleted (AC7)
    old = rig.failed_job()
    assert rig.cli("retry", "1")[0] == 0
    assert rig.cli("clear")[1] == "cleared 1 job\n"
    assert rig.runs().work(old.run).is_dir()  # job 2 still refers to it
    rig.work(Scripted(OK))
    assert rig.q.jobs()[0].status == "done"
    assert rig.cli("clear")[1] == "cleared 1 job\n"
    assert not rig.runs().work(old.run).exists() and not rig.runs().record_path(old.run).exists()


@pytest.mark.parametrize(
    "args, ok",
    [(["retry", "--fresh", "1"], True), (["retry", "1", "--fresh"], True), (["retry", "--fresh"], False),
     (["retry", "--fresh", "--fresh", "1"], False), (["retry", "--bogus", "1"], False), (["retry", "x"], False)],
)  # fmt: skip
def test_retry_takes_an_optional_fresh_flag_and_one_id(rig, args, ok):
    # bug: --fresh is taken for the id, accepted twice, or any other flag is accepted
    rig.failed_job()
    code, _, err = rig.cli(*args)
    assert (code == 0) == ok and (ok or ("usage:" in err and "retry [--fresh] <id>" in err))


def test_the_runner_hands_extra_environment_to_the_child_only_when_given(tmp_path):
    # bug: the env is dropped, or replaces the whole environment so the child loses PATH
    code = "import os;print(os.environ.get('DOCK_JR_X'), 'PATH' in os.environ)"
    lines: list[str] = []
    cli_queue.subprocess_runner([sys.executable, "-c", code], str(tmp_path), lines.append, lambda pid: None,
                                env={"DOCK_JR_X": "1"})  # fmt: skip
    cli_queue.subprocess_runner([sys.executable, "-c", code], str(tmp_path), lines.append, lambda pid: None)
    assert lines == ["1 True\n", "None True\n"] and "DOCK_JR_X" not in os.environ
