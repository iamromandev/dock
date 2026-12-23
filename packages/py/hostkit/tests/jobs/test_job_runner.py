"""The job runner: order, argv, grants re-check, recording, cancel and stop with real children."""

import contextlib
import os
import signal
import stat
import subprocess
import sys
import threading
import time

import pytest
from hostkit import pidstart
from hostkit import queue as procs
from hostkit.mesh import jobs
from hostkit.mesh.jobs import JobRunner

from jobdata import ARG0, INSTALLED, OTHER, OWNER, PLUGIN, queue_job, request, wait_for


class Spawn:
    """A fake `spawn`: records every call, writes `outputs` into the out folder, answers `codes` in turn.
    With `hold`, the call waits for it (to see that jobs do not overlap)."""

    def __init__(self, codes=(0,), outputs=None, hold=None):
        self.calls, self.codes, self.outputs, self.hold = [], list(codes), outputs or {}, hold
        self.running, self.overlap = 0, False

    def __call__(self, argv, cwd, log, on_start, **kw):
        self.running += 1
        self.overlap |= self.running > 1
        self.calls.append((argv, cwd, log))
        on_start(os.getpid(), None)
        try:
            for name, data in self.outputs.items():
                (jobs_dir(cwd) / name).write_bytes(data)
            if self.hold is not None:
                self.hold.wait(10)
            return self.codes.pop(0) if self.codes else 0
        finally:
            self.running -= 1


def jobs_dir(cwd):
    from pathlib import Path

    return Path(cwd)


def runner_for(js, spawn, **kw):
    r = JobRunner(js, "/bin/dock", spawn=spawn, poll=0.05, **kw)
    r.start()
    return r


def status(js, n):
    return js.get(n, OWNER)["status"]


def test_jobs_run_oldest_first_one_at_a_time_and_a_finished_job_is_done_with_exit_0(jobstore):
    # bug: two jobs at once (a GPU shared), newest first, a finished job left "running"
    a, b = queue_job(jobstore), queue_job(jobstore, name="b.mp4")
    hold = threading.Event()
    spawn = Spawn(hold=hold)
    r = runner_for(jobstore, spawn)
    try:
        wait_for(lambda: len(spawn.calls) == 1)
        assert status(jobstore, a) == "running" and status(jobstore, b) == "queued"
        hold.set()
        wait_for(lambda: status(jobstore, b) == "done")
    finally:
        r.stop()
    assert status(jobstore, a) == "done" and not spawn.overlap
    assert jobstore.get(a, OWNER)["exit"] == 0
    assert [c[0][-1].endswith("talk.mp4") for c in spawn.calls] == [True, False]


def test_a_command_job_gets_in_out_and_the_sent_file_as_an_absolute_path_and_runs_in_out(jobstore):
    # bug: --in/--out missing, a file argument left as an index, a relative path
    n = queue_job(jobstore)
    spawn = Spawn()
    r = runner_for(jobstore, spawn)
    try:
        wait_for(lambda: status(jobstore, n) == "done")
    finally:
        r.stop()
    d = jobstore.dir(n)
    argv, cwd, log = spawn.calls[0]
    assert argv == [
        "/bin/dock",
        "--in",
        str(d / "in"),
        "--out",
        str(d / "out"),
        ARG0,
        "run",
        str(d / "in/talk.mp4"),
    ]
    assert cwd == str(d / "out") and log == d / "log"


def test_a_job_without_an_input_folder_reads_from_its_out_folder(jobstore):
    # bug: --in pointing at an empty in/ when the sender gave no --in
    n = jobstore.create(OWNER, request(has_in=False))
    jobstore.start(n, OWNER)
    spawn = Spawn()
    r = runner_for(jobstore, spawn)
    try:
        wait_for(lambda: status(jobstore, n) == "done")
    finally:
        r.stop()
    d = jobstore.dir(n)
    assert spawn.calls[0][0][1:5] == ["--in", str(d / "out"), "--out", str(d / "out")]


def test_a_failing_job_records_its_exit_code_and_a_spawn_that_raises_fails_it_without_stopping_the_queue(
    jobstore,
):
    # bug: one bad job stopping the runner; the exit code lost
    bad, boom, good = queue_job(jobstore), queue_job(jobstore, name="b"), queue_job(jobstore, name="c")
    codes = [3]

    def spawn(argv, cwd, log, on_start, **_kw):
        if argv[-1].endswith("/b"):
            raise OSError("no such exe")
        return codes.pop(0) if codes else 0

    r = runner_for(jobstore, spawn)
    try:
        wait_for(lambda: status(jobstore, good) == "done")
    finally:
        r.stop()
    got = jobstore.get(bad, OWNER)
    assert (got["status"], got["exit"], got["error"]) == ("failed", 3, "exit 3")
    assert (
        jobstore.get(boom, OWNER)["status"] == "failed"
        and "could not run" in jobstore.get(boom, OWNER)["error"]
    )


FLOW = "[[step]]\nplugin = 'x'\n"


def flow_job(js, grants):
    n = js.create(OWNER, request(kind="flow", flow=FLOW, args=["k=v"], grants=grants))
    js.start(n, OWNER)
    return n


def test_a_flow_runs_only_when_this_machine_computes_the_grants_that_were_approved(jobstore):
    # bug: a flow run with different permissions than the sender approved
    ok, changed = flow_job(jobstore, ["p 1.0 net"]), flow_job(jobstore, ["p 1.0 net"])
    seen = []

    def grants_for(path):
        seen.append(path)
        return ["p 1.0 net"] if len(seen) == 1 else ["p 1.0 net", "p 1.0 host:run"]

    spawn = Spawn()
    r = runner_for(jobstore, spawn, grants_for=grants_for)
    try:
        wait_for(lambda: status(jobstore, changed) == "failed")
    finally:
        r.stop()
    d = jobstore.dir(ok)
    assert status(jobstore, ok) == "done" and len(spawn.calls) == 1
    assert spawn.calls[0][0][5:] == ["flow", "run", str(d / "flow.toml"), "--yes", "k=v"]
    rec = jobstore.get(changed, OWNER)
    assert rec["error"].startswith("grants differ") and "host:run" in rec["error"]
    assert "grants differ" in (jobstore.dir(changed) / "log").read_text()


@pytest.mark.parametrize("grants_for", [None, lambda p: 1 / 0])
def test_a_flow_that_cannot_be_checked_is_failed_not_run(jobstore, grants_for):
    # bug: no checker (or a checker that crashes) meaning "run it anyway"
    n = flow_job(jobstore, ["p 1.0"])
    spawn = Spawn()
    r = runner_for(jobstore, spawn, grants_for=grants_for)
    try:
        wait_for(lambda: status(jobstore, n) == "failed")
    finally:
        r.stop()
    assert spawn.calls == []


def exe_script(tmp_path, body: str) -> str:
    path = tmp_path / "fake-dock"
    path.write_text(f"#!{sys.executable}\n{body}\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return str(path)


def test_the_real_child_has_no_stdin_no_terminal_runs_in_out_and_writes_its_log(jobstore, tmp_path):
    # bug: a child that waits on a terminal for ever, a log that is not written, the wrong working folder
    exe = exe_script(
        tmp_path,
        "import os, sys\n"
        "print('stdin:', repr(sys.stdin.read()))\n"
        "print('cwd:', os.getcwd())\n"
        "print('term:', os.environ.get('TERM'))\n"
        "print('argv:', sys.argv[1])\n"
        "open('result.wav', 'wb').write(b'wav')\n",
    )
    n = queue_job(jobstore)
    r = JobRunner(jobstore, exe, poll=0.05)
    r.start()
    try:
        wait_for(lambda: status(jobstore, n) == "done")
    finally:
        r.stop()
    d = jobstore.dir(n)
    log = (d / "log").read_text()
    assert "stdin: ''" in log and f"cwd: {os.path.realpath(d / 'out')}" in log and "term: None" in log
    assert "argv: --in" in log and stat.S_IMODE((d / "log").stat().st_mode) == 0o600
    assert (d / "out/result.wav").read_bytes() == b"wav"


SLEEPER = "import time\nprint('started', flush=True)\ntime.sleep(60)\n"


def test_cancelling_a_running_job_stops_it_within_ten_seconds_and_it_is_cancelled(jobstore, tmp_path):
    # bug: a cancel that only marks the record while the process runs on; the next job blocked behind it
    n, after = queue_job(jobstore), queue_job(jobstore, name="b")
    r = JobRunner(jobstore, exe_script(tmp_path, SLEEPER), poll=0.05)
    r.start()
    try:
        wait_for(
            lambda: (
                "started" in (jobstore.dir(n) / "log").read_text()
                if (jobstore.dir(n) / "log").exists()
                else False
            )
        )
        assert jobstore.cancel(n, OWNER) == "running"
        assert r.cancel(n) is True and r.cancel(after) is False
        wait_for(lambda: status(jobstore, n) == "cancelled", 10)
        wait_for(
            lambda: (
                "started" in (jobstore.dir(after) / "log").read_text()
                if (jobstore.dir(after) / "log").exists()
                else False
            )
        )
    finally:
        r.stop()


def test_stopping_the_runner_ends_the_child_and_fails_the_job_as_interrupted(jobstore, tmp_path):
    # bug: a gateway that stops but leaves a job process running under nobody
    n = queue_job(jobstore)
    r = JobRunner(jobstore, exe_script(tmp_path, SLEEPER), poll=0.05)
    r.start()
    wait_for(
        lambda: (jobstore.dir(n) / "log").exists() and "started" in (jobstore.dir(n) / "log").read_text()
    )
    r.stop()
    rec = jobstore.get(n, OWNER)
    assert (rec["status"], rec["error"]) == ("failed", "interrupted")


def test_start_fails_what_a_dead_run_left_running_and_then_runs_the_queued_jobs(jobstore):
    # bug: a job stuck "running" blocking nothing but never reported; queued work lost after a restart
    stuck, waiting = queue_job(jobstore), queue_job(jobstore, name="b")
    jobstore.claim_next()
    spawn = Spawn()
    r = runner_for(jobstore, spawn)
    try:
        wait_for(lambda: status(jobstore, waiting) == "done")
    finally:
        r.stop()
    assert jobstore.get(stuck, OWNER)["error"] == "interrupted" and len(spawn.calls) == 1


def test_wake_starts_a_job_queued_while_the_runner_is_idle(jobstore):
    # bug: a new job waiting for the next poll
    spawn = Spawn()
    r = JobRunner(jobstore, "/bin/dock", spawn=spawn, poll=60)
    r.start()
    try:
        n = queue_job(jobstore)
        r.wake()
        wait_for(lambda: status(jobstore, n) == "done", 5)
    finally:
        r.stop()


def test_the_runner_sweeps_old_finished_jobs_on_its_schedule(jobstore, clock):
    # bug: retention that never runs in the serving process
    old = queue_job(jobstore)
    jobstore.claim_next()
    jobstore.finish(old, 0, None)
    clock.now += jobs.KEEP_SECONDS + 1
    r = runner_for(jobstore, Spawn(), sweep_every=0.05)
    try:
        wait_for(lambda: not jobstore.dir(old).exists())
    finally:
        r.stop()


# cancel races, sharing and pairing changes, plugin changes ------------------------------------------------------------
def test_a_cancel_that_lands_between_claim_and_spawn_means_the_job_never_starts(jobstore, monkeypatch):
    # bug: a cancel recorded before the runner knew the job, so the process starts and runs to the end
    n = queue_job(jobstore)
    real = jobstore.claim_next

    def claim_then_cancel():
        rec = real()
        if rec is not None:
            jobstore.cancel(rec["n"], OWNER)  # what the gateway does; the runner's _current is not set yet
        return rec

    monkeypatch.setattr(jobstore, "claim_next", claim_then_cancel)
    spawn = Spawn()
    r = runner_for(jobstore, spawn)
    try:
        wait_for(lambda: status(jobstore, n) == "cancelled")
    finally:
        r.stop()
    assert spawn.calls == []


def test_jobs_wait_in_the_queue_while_job_sharing_is_off_and_run_once_it_is_on_again(jobstore):
    # bug: `share jobs off` leaving the runner to run what peers already sent
    stuck = queue_job(jobstore, name="stuck.mp4")
    assert jobstore.claim_next()["n"] == stuck  # left "running", as after a crash
    n = queue_job(jobstore)
    on = [False]
    spawn = Spawn()
    r = runner_for(jobstore, spawn, sharing=lambda: on[0])
    try:
        time.sleep(0.4)
        # sharing off: the store is not touched, so no recovery either
        assert status(jobstore, n) == "queued" and spawn.calls == []
        assert status(jobstore, stuck) == "running"
        on[0] = True
        r.wake()
        wait_for(lambda: status(jobstore, n) == "done")
    finally:
        r.stop()
    rec = jobstore.get(stuck, OWNER)
    assert (rec["status"], rec["error"]) == ("failed", "interrupted")  # the sweep of recovery ran


def test_a_job_whose_sender_is_no_longer_paired_fails_and_is_not_run(jobstore):
    # bug: an unpaired machine's queued job still running here
    gone, kept = queue_job(jobstore, owner=OTHER), queue_job(jobstore, name="b")
    spawn = Spawn()
    r = runner_for(jobstore, spawn, is_paired=lambda fp: fp == OWNER)
    try:
        wait_for(lambda: status(jobstore, kept) == "done")
    finally:
        r.stop()
    rec = jobstore.get(gone, OTHER)
    assert (rec["status"], rec["error"]) == ("failed", "sender is no longer paired")
    assert len(spawn.calls) == 1


@pytest.mark.parametrize(
    "now, error",
    [({PLUGIN: "2.0"}, f"plugin {PLUGIN} is now 2.0"), ({}, f"plugin {PLUGIN} was removed")],
)
def test_a_job_does_not_run_when_a_plugin_it_needs_changed_or_went_since_it_was_accepted(
    tmp_path, clock, now, error
):
    # bug: a job accepted against plugin 1.0 running on whatever is installed when its turn comes
    have = dict(INSTALLED)
    js = jobs.JobStore(tmp_path / "jobs", installed=lambda: dict(have), clock=clock)
    n = queue_job(js)
    have.clear()
    have.update(now)
    spawn = Spawn()
    r = runner_for(js, spawn)
    try:
        wait_for(lambda: status(js, n) == "failed")
    finally:
        r.stop()
    job = js.get(n, OWNER)
    assert job is not None and job["error"] == error and spawn.calls == []


def test_a_job_log_is_capped_and_the_job_still_finishes(jobstore, tmp_path, monkeypatch):
    # bug: a plugin printing gigabytes into the log until the disk is full (or blocking on a full pipe)
    monkeypatch.setattr(jobs, "MAX_LOG_BYTES", 2000)
    exe = exe_script(tmp_path, "for i in range(3000):\n    print('line', i, 'x' * 100)\nprint('end')\n")
    n = queue_job(jobstore)
    r = JobRunner(jobstore, exe, poll=0.05)
    r.start()
    try:
        wait_for(lambda: status(jobstore, n) == "done")
    finally:
        r.stop()
    log = (jobstore.dir(n) / "log").read_text()
    assert 2000 <= len(log) < 2400 and log.startswith("line 0") and "truncated" in log


GRANDCHILD = (
    "import subprocess, sys, time\n"
    "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
    "open('grandchild.pid', 'w').write(str(p.pid))\n"
    "print('started', flush=True)\n"
    "time.sleep(60)\n"
)


def logged(js, n) -> str:
    path = js.dir(n) / "log"
    return path.read_text() if path.exists() else ""


def test_cancelling_a_job_stops_the_processes_it_started_too(jobstore, tmp_path):
    # bug: only the leader signalled, so a plugin's own children run on for ever after a cancel
    n = queue_job(jobstore)
    r = JobRunner(jobstore, exe_script(tmp_path, GRANDCHILD), poll=0.05)
    r.start()
    pidfile = jobstore.dir(n) / "out" / "grandchild.pid"
    grandchild = 0
    try:
        wait_for(lambda: pidfile.exists() and pidfile.read_text() and "started" in logged(jobstore, n))
        grandchild = int(pidfile.read_text())
        jobstore.cancel(n, OWNER)
        assert r.cancel(n)
        wait_for(lambda: status(jobstore, n) == "cancelled", 10)
        wait_for(lambda: not procs._alive(grandchild), 10)
    finally:
        r.stop()
        if grandchild:
            with contextlib.suppress(OSError):
                os.kill(grandchild, signal.SIGKILL)


def test_stop_group_leaves_a_pid_alone_when_its_start_time_is_not_the_one_saved():
    # bug: a reused pid (another program) signalled because the job that owned it is long gone
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
    try:
        jobs.stop_group(child.pid, 0.2, "not its start time")
        time.sleep(0.3)
        assert child.poll() is None
        jobs.stop_group(child.pid, 0.2, pidstart.fingerprint(child.pid))
        assert child.wait(5) is not None
    finally:
        child.kill()
        child.wait()
