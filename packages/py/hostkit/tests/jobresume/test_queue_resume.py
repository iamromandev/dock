"""Queue jobs that remember a flow run: fields, tolerant loading, retry with a check, set_run, clear."""

import fcntl
import json
import os

import pytest
from hostkit.flowruns import RunError, Runs, new_name
from hostkit.queue import Queue


@pytest.fixture
def q(tmp_path):
    return Queue(tmp_path / "home")


def flow_job(q, **kw):
    return q.add(["flow", "run"], "/w", "/i", "/o", kind="flow", snapshot="TEXT", label="flow run f", **kw)


def failed_flow(q, run=None):
    job = flow_job(q)
    q.update(job.id, status="failed", exit=1, run=run or new_name())
    return q.jobs()[-1]


def rewrite(q, job, **fields):
    path = q._path(job.id)
    raw = json.loads(path.read_text())
    for k, v in fields.items():
        if v is KeyError:
            raw.pop(k, None)
        else:
            raw[k] = v
    path.write_text(json.dumps(raw))


@pytest.mark.parametrize(
    "fields",
    [
        {"run": KeyError, "resume": KeyError, "resume_from": KeyError},  # a record from before this change
        {"run": "../../etc", "resume": True, "resume_from": 2},
        {"run": new_name(), "resume": "yes", "resume_from": 2},
        {"run": new_name(), "resume": True, "resume_from": -1},
        {"run": new_name(), "resume": True, "resume_from": True},
        {"run": None, "resume": True, "resume_from": 2},  # a resume of nothing
        {"run": 5, "resume": False, "resume_from": None},
    ],
)
def test_a_record_with_missing_or_bad_run_fields_still_loads_with_defaults(q, fields):
    # bug: an old job file or one with a hostile run name makes the job vanish from the queue (or reach a path)
    job = flow_job(q)
    rewrite(q, job, **fields)
    (loaded,) = q.jobs()
    assert (loaded.run, loaded.resume, loaded.resume_from) == (None, False, None)


def test_valid_run_fields_survive_a_save_and_load(q):
    # bug: the new fields are not written, so a runner restart forgets which run a job resumes
    name = new_name()
    job = flow_job(q)
    q.update(job.id, run=name, resume=True, resume_from=3)
    assert [(j.run, j.resume, j.resume_from) for j in q.jobs()] == [(name, True, 3)]


def test_set_run_stores_a_name_and_ends_a_resume(q):
    # bug: a job that starts over keeps its resume marker, or a bad name is stored
    job = flow_job(q)
    q.update(job.id, run=new_name(), resume=True, resume_from=2)
    name = new_name()
    q.set_run(job.id, name)
    assert [(j.run, j.resume, j.resume_from) for j in q.jobs()] == [(name, False, None)]
    with pytest.raises(RunError):
        q.set_run(job.id, "../x")
    with pytest.raises(
        OSError
    ):  # not saved: the caller must not start a child that names a run nobody recorded
        q.set_run(99, name)


def _kept_run(runs):
    work, lock = runs.new()
    lock.release()
    return work.name


@pytest.mark.parametrize("shared", [False, True])
def test_set_run_deletes_the_run_it_replaces_unless_another_job_refers_to_it(q, tmp_path, shared):
    # bug: a job that starts over leaves the run it gave up on in the flows folder for good, or deletes one a
    # queued retry still resumes
    runs = Runs(tmp_path / "home")
    old = _kept_run(runs)
    job = flow_job(q)
    q.update(job.id, run=old)
    if shared:
        other = flow_job(q)
        q.update(other.id, run=old, status="failed")
    name = new_name()
    q.set_run(job.id, name)
    assert runs.work(old).exists() is shared
    assert q.set_run(job.id, name) is None  # the same name again deletes nothing and does not raise


def test_a_flow_job_left_running_by_a_dead_runner_is_requeued_to_resume_its_run(q):
    # bug: a crashed runner's flow job starts over and orphans its interrupted run; or a command job is marked to resume
    flow = flow_job(q)
    name = new_name()
    q.update(flow.id, status="running", run=name)
    cmd = q.add(["dm"], "/w", None, None)
    q.update(cmd.id, status="running")
    fresh = flow_job(q)  # a flow job that had no run yet
    q.update(fresh.id, status="running")
    q.requeue_orphans(kill_after=0)
    got = {j.id: (j.status, j.run, j.resume) for j in q.jobs()}
    assert got == {
        flow.id: ("queued", name, True),
        cmd.id: ("queued", None, False),
        fresh.id: ("queued", None, False),
    }


def test_retry_runs_its_check_without_the_queue_lock_and_rechecks_the_job_after(q):
    # bug: a slow flow check blocks every add, claim and cancel; or a job that changed during the check is retried
    job = failed_flow(q)
    seen = []

    def check(j):
        fd = os.open(q.root / "add.lock", os.O_WRONLY | os.O_CREAT)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)  # raises when retry still holds the lock
            seen.append("free")
        finally:
            os.close(fd)
        q.update(j.id, status="queued")  # something else claims or requeues it meanwhile
        return 3, None

    assert q.retry(job.id, check=check) == (None, None) and seen == ["free"]
    assert [j.id for j in q.jobs()] == [job.id]


@pytest.mark.parametrize(
    "case, fresh, check, expect",
    [
        ("resumable", False, lambda j: (3, None), ("run", True, 3, None)),
        ("not resumable", False, lambda j: (None, "its run is gone"), (None, False, None, "its run is gone")),
        ("fresh asked", True, "never", (None, False, None, None)),
        ("check raises", False, "raise", (None, False, None, "its run cannot be checked")),
        ("no check given", False, None, (None, False, None, None)),
        ("command job", False, "never", (None, False, None, None)),
        ("flow job without a run", False, "never", (None, False, None, None)),
    ],
)
def test_retry_resumes_only_a_flow_job_whose_run_the_check_accepts(q, case, fresh, check, expect):
    # bug: retry resumes a run nobody checked, ignores --fresh, keeps a stale run on a fresh job, or crashes when
    # the check does
    if case == "command job":
        job = q.add(["dm"], "/w", None, None)
        q.update(job.id, status="failed", run=new_name())
    elif case == "flow job without a run":
        job = flow_job(q)
        q.update(job.id, status="failed")
    else:
        job = failed_flow(q)
    old = q.jobs()[-1]
    calls = []

    def run_check(j):
        calls.append(j.id)
        if check == "raise":
            raise OSError("boom")
        if check == "never":
            raise AssertionError("check must not be called")
        return check(j)

    new, reason = q.retry(old.id, fresh=fresh, check=run_check if check is not None else None)
    assert new is not None and new.id != old.id and new.status == "queued"
    run, resume, step, why = expect
    assert (new.run, new.resume, new.resume_from, reason) == (old.run if run else None, resume, step, why)
    assert [j.run for j in q.jobs() if j.id == new.id] == [new.run]  # saved, not only returned
    assert calls == ([old.id] if check not in ("never", None) and not fresh else [])


def test_retry_of_a_job_that_cannot_be_retried_gives_none(q):
    # bug: a live or missing job is retried, or the tuple is not returned for a refusal
    job = failed_flow(q)
    q.update(job.id, status="running")
    assert q.retry(job.id) == (None, None) and q.retry(99) == (None, None)


def test_clear_deletes_the_runs_of_cleared_jobs_and_keeps_one_a_remaining_job_uses(q, tmp_path):
    # bug: clear leaves every kept run behind forever, or deletes the run a queued retry is about to resume, or one
    # that something is still running
    runs = Runs(tmp_path / "home")
    names = []
    for _ in range(4):
        work, lock = runs.new()
        lock.release()
        names.append(work.name)
    gone, shared, held, plain = names
    jobs = [failed_flow(q, run=n) for n in (gone, shared, held)]
    plain_job = failed_flow(q, run=plain)
    new, _ = q.retry(
        jobs[1].id, check=lambda j: (1, None)
    )  # a queued retry of the shared run stays after clear
    assert new is not None and new.run == shared
    q.update(plain_job.id, run=None)
    lock = runs.claim(held)
    assert lock is not None
    assert q.clear() == 4
    lock.release()
    assert [(n, runs.work(n).exists()) for n in names] == [
        (gone, False),
        (shared, True),
        (held, True),
        (plain, True),
    ]
    assert [j.id for j in q.jobs()] == [new.id]
