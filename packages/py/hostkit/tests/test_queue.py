"""The job queue store: ids, atomic files, permissions, corrupt files, order, runner lock."""

import contextlib
import multiprocessing
import os
import signal
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import pytest
from hostkit import pidstart, queue


@pytest.fixture
def q():
    return queue.Queue(Path(tempfile.mkdtemp(prefix="dock-queue-")))


def _add_many(home, n):
    q = queue.Queue(Path(home))
    for _ in range(n):
        q.add(["x"], "/", None, None)


def test_ids_count_up_even_with_two_concurrent_adders(q):
    # bug: id = max+1 without the lock hands the same id to two adders, one job overwrites the other
    assert q.add(["a"], "/w", None, None).id == 1
    procs = [multiprocessing.Process(target=_add_many, args=(str(q.root.parent), 15)) for _ in range(2)]
    for p in procs:
        p.start()
    for p in procs:
        p.join()
    ids = [j.id for j in q.jobs()]
    assert ids == list(range(1, 32))


def test_ids_are_never_reused_after_a_job_file_is_deleted(q):
    # bug: id = max+1 hands a deleted job's id (and its old log) to a new job
    q.add(["a"], "/", None, None)
    b = q.add(["b"], "/", None, None)
    (q.root / "jobs" / f"{b.id:08d}.json").unlink()
    assert q.add(["c"], "/", None, None).id == 3
    (q.root / "next_id").write_text("junk")  # a broken counter falls back to max+1
    assert q.add(["d"], "/", None, None).id == 4


def test_job_files_are_private_and_hold_the_fields(q):
    # bug: a world-readable queue dir or file; a job that does not round-trip
    job = q.add(["image", "x"], "/w", "/i", "/o")
    assert stat.S_IMODE(q.root.stat().st_mode) == 0o700
    assert stat.S_IMODE(q.jobs_dir.stat().st_mode) == 0o700
    f = q.root / "jobs" / f"{job.id:08d}.json"
    assert stat.S_IMODE(f.stat().st_mode) == 0o600
    assert not list((q.root / "jobs").glob("*.tmp"))
    got = q.jobs()[0]
    assert (got.args, got.cwd, got.in_dir, got.out_dir, got.status, got.kind) == (
        ["image", "x"],
        "/w",
        "/i",
        "/o",
        "queued",
        "command",
    )


def test_corrupt_files_are_skipped_with_one_warning_each(q, capsys):
    # bug: one broken file hides the whole queue or crashes `dock queue list` / update; a wrong-typed or
    # misnamed job is run; a non-ASCII digit name is read as an id; a newer version's extra key reads as corrupt
    q.add(["a"], "/", None, None)
    good = '"cwd": "/", "in_dir": null, "out_dir": null'
    jobs = q.root / "jobs"
    (jobs / "00000002.json").write_text("{nope")
    (jobs / "00000003.json").write_text('{"id": 3}')
    (jobs / "00000004.json").write_text('{"id": 4, "args": "rm -rf", ' + good + "}")
    (jobs / "00000005.json").write_text('{"id": 9, "args": ["x"], ' + good + "}")
    (jobs / "00000006.json").write_text('{"id": 6, "args": ["x"], "status": 1, ' + good + "}")
    (jobs / "00000007.json").write_text('{"id": 7, "args": ["x"], "new_key": 1, ' + good + "}")
    (jobs / "٣.json").write_text('{"id": 3, "args": ["x"], ' + good + "}")
    assert [j.id for j in q.jobs()] == [1, 7]
    assert q.update(2, status="done") is None
    err = capsys.readouterr().err
    assert [err.count(f"0000000{n}") for n in (2, 3, 4, 5, 6, 7)] == [2, 1, 1, 1, 1, 0]
    assert "٣" not in err


def test_next_queued_is_lowest_id_and_update_persists(q):
    # bug: runner takes jobs out of order or re-runs a finished one
    a, b, c = (q.add([n], "/", None, None) for n in "abc")
    q.update(a.id, status="done", exit=0, ended=1.0)
    assert q.next_queued().id == b.id
    q.update(b.id, status="running", started=2.0)
    assert q.next_queued().id == c.id
    assert q.jobs()[0].status == "done" and q.jobs()[1].started == 2.0


def test_claim_next_marks_the_lowest_queued_running_and_skips_a_cancelled_one(q):
    # bug: the runner picks a job and marks it later, so a cancel in between is lost and the job runs anyway
    a, b = q.add(["a"], "/", None, None), q.add(["b"], "/", None, None)
    assert q.cancel(a.id).status == "queued"  # the job as it was
    got = q.claim_next()
    assert (got.id, got.status, got.started is not None) == (b.id, "running", True)
    assert q.jobs()[1].status == "running"
    assert q.claim_next() is None
    assert q.jobs()[0].status == "cancelled" and q.jobs()[0].ended is not None


def test_cancel_only_changes_a_queued_job(q):
    # bug: cancel overwrites a running or finished job's status, or invents a job for an unknown id
    jobs = [q.add([s], "/", None, None) for s in ("running", "done", "failed", "cancelled")]
    for j in jobs:
        q.update(j.id, status=j.args[0])
    for j in jobs:
        assert q.cancel(j.id).status == j.args[0]
    assert [j.status for j in q.jobs()] == ["running", "done", "failed", "cancelled"]
    assert q.cancel(99) is None


def test_retry_makes_a_new_queued_job_with_the_same_fields(q):
    # bug: retry reuses the id (and old log), drops the grants a flow was approved with, or retries a live job
    a = q.add(["flow", "run", "/f.toml"], "/w", "/i", "/o", kind="flow", grants=["p 1 perm:network"])
    q.update(a.id, status="failed", exit=1, ended=1.0, error="x")
    new = q.retry(a.id)[0]
    assert new is not None and new.id == 2
    assert (
        new.args,
        new.cwd,
        new.in_dir,
        new.out_dir,
        new.kind,
        new.grants,
        new.status,
        new.exit,
        new.error,
    ) == (a.args, "/w", "/i", "/o", "flow", ["p 1 perm:network"], "queued", None, None)
    assert q.jobs()[1].grants == ["p 1 perm:network"]
    q.update(a.id, status="cancelled")
    assert q.retry(a.id)[0].id == 3
    for status in ("queued", "running", "done"):
        q.update(a.id, status=status)
        assert q.retry(a.id)[0] is None
    assert q.retry(99)[0] is None and len(q.jobs()) == 3


def test_clear_removes_finished_jobs_and_logs_and_keeps_live_ones(q):
    # bug: clear deletes a queued or running job, leaves logs behind, or the next id reuses a cleared one
    for s in ("queued", "running", "done", "failed", "cancelled"):
        j = q.add([s], "/", None, None)
        q.update(j.id, status=s)
        q.log_path(j.id).write_text(s)
    assert q.clear() == 3
    assert [j.status for j in q.jobs()] == ["queued", "running"]
    assert sorted(p.name for p in q.root.glob("*.log")) == ["1.log", "2.log"]
    assert q.add(["x"], "/", None, None).id == 6


def _hold_lock(home, ready, done):
    with queue.Queue(Path(home)).lock():
        ready.set()
        done.wait(30)


def test_lock_is_held_by_a_live_runner_and_taken_over_from_a_dead_one(q):
    # bug: two runners at once; or a dead runner whose pid was reused blocks the queue forever
    with q.lock():
        with pytest.raises(queue.LockHeld) as e:
            with q.lock():
                pass
        assert e.value.pid == os.getpid()
    (q.root / "runner.lock").write_text(str(os.getppid()))  # a live pid, but nobody holds the lock
    with q.lock():
        assert (q.root / "runner.lock").read_text().strip() == str(os.getpid())
    ready, done = multiprocessing.Event(), multiprocessing.Event()
    p = multiprocessing.Process(target=_hold_lock, args=(str(q.root.parent), ready, done))
    p.start()
    try:
        assert ready.wait(30)
        with pytest.raises(queue.LockHeld) as e:
            with q.lock():
                pass
        assert e.value.pid == p.pid
    finally:
        done.set()
        p.join()
    with q.lock():  # the other runner's exit freed it
        pass


def _orphan(ignore_term: bool) -> int:
    """A process that is not our child (so nothing here reaps it), optionally deaf to SIGTERM."""
    trap = "trap '' TERM; " if ignore_term else ""
    out = subprocess.run(
        ["sh", "-c", f"({trap}exec sleep 60) >/dev/null 2>&1 </dev/null & echo $!"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return int(out)


def _gone(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


@pytest.mark.parametrize(
    "ignore_term, saved", [(False, "same"), (True, "same"), (False, "other"), (False, None)]
)
def test_requeue_orphans_stops_a_still_running_child_then_queues_the_job(q, ignore_term, saved):
    # bug: a job running when the runner died stays "running" forever, or its child (still alive after a
    # SIGKILL of the runner) keeps running while the next runner starts the same job again; or, after a reboot
    # or crash, a process that merely got the saved pid (another start time, or none saved) is killed
    a = q.add(["a"], "/", None, None)
    pid = _orphan(ignore_term)
    try:
        lstart = {"same": pidstart.fingerprint(pid), "other": "Mon Jan  1 00:00:00 2001", None: None}[saved]
        q.update(a.id, status="running", started=1.0, pid=pid, lstart=lstart)
        q.requeue_orphans(kill_after=0.5)
        job = q.jobs()[0]
        assert (job.status, job.started, job.pid, job.lstart) == ("queued", None, None, None)
        deadline = time.monotonic() + 5
        while saved == "same" and not _gone(pid) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert _gone(pid) == (saved == "same")
    finally:
        with contextlib.suppress(OSError):
            os.kill(pid, signal.SIGKILL)


def test_requeue_orphans_leaves_a_job_whose_process_cannot_be_checked(q, monkeypatch, capsys):
    # bug: `ps` fails while the old child still runs, so the job is queued again and runs twice at once
    a = q.add(["a"], "/", None, None)
    pid = _orphan(False)
    try:
        lstart = pidstart.fingerprint(pid)
        q.update(a.id, status="running", started=1.0, pid=pid, lstart=lstart)
        with monkeypatch.context() as m:
            m.setattr(pidstart, "fingerprint", lambda pid: None)
            q.requeue_orphans(kill_after=0.5)
        job = q.jobs()[0]
        assert (job.status, job.pid, job.lstart) == ("running", pid, lstart)
        assert not _gone(pid)
        assert f"job {a.id}" in capsys.readouterr().err
        q.requeue_orphans(kill_after=0.5)  # `ps` answers again
        assert q.jobs()[0].status == "queued"
    finally:
        with contextlib.suppress(OSError):
            os.kill(pid, signal.SIGKILL)


def test_a_flow_snapshot_is_saved_with_its_job_private_copied_on_retry_and_removed_by_clear(q):
    # bug: the approved copy is world-readable; a job exists (claimable) without its snapshot; the label is lost;
    # retry points the new job at the old job's snapshot (which clear then deletes); clear leaves snapshots behind
    a = q.add(
        ["flow", "run", "--keep"],
        "/w",
        None,
        None,
        kind="flow",
        grants=["g"],
        snapshot="TEXT",
        label="flow run f.toml x=1",
    )
    snap = q.snapshot_path(a.id)
    assert (a.args, snap.read_text(), a.label) == (
        ["flow", "run", "--keep", str(snap)],
        "TEXT",
        "flow run f.toml x=1",
    )
    assert stat.S_IMODE(snap.stat().st_mode) == 0o600 and q.jobs()[0].label == a.label
    q.update(a.id, status="failed")
    new = q.retry(a.id)[0]
    assert new is not None and new.args == ["flow", "run", "--keep", str(q.snapshot_path(new.id))]
    assert (q.snapshot_path(new.id).read_text(), new.label, new.grants) == ("TEXT", a.label, ["g"])
    assert q.clear() == 1
    assert not snap.exists() and q.snapshot_path(new.id).exists()
    q.snapshot_path(3).mkdir()  # the snapshot cannot be written: no job is left behind for a runner to claim
    with pytest.raises(OSError):
        q.add(["flow", "run"], "/w", None, None, kind="flow", snapshot="TEXT")
    assert [j.id for j in q.jobs()] == [new.id]


def test_listing_a_thousand_jobs_is_fast(q):
    # bug: listing re-reads or locks per job and gets slow
    for _ in range(1000):
        q.add(["x"], "/", None, None)
    best = float("inf")
    for _ in range(3):  # the best of 3: one slow run on a busy machine is not the code
        t = time.perf_counter()
        assert len(q.jobs()) == 1000
        best = min(best, time.perf_counter() - t)
    assert best < 0.2
