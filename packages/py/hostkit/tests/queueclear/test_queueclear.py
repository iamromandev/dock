"""Queue.cleanable / clear(before=, only=): which finished jobs `dock clean` may delete, and deleting only those."""

import os
import time

import pytest
from hostkit.flowruns import Runs
from hostkit.queue import Queue


@pytest.fixture
def q(tmp_path) -> Queue:
    return Queue(tmp_path / "home")


def _job(q: Queue, status: str, ended: float | None = None, **fields):
    job = q.add(["echo", "x"], "/tmp", None, None)
    return q.update(job.id, status=status, ended=ended, **fields)


def test_only_finished_jobs_older_than_the_cutoff_are_cleanable_by_end_or_file_time(q):
    # bug: a queued or running job is offered, a recent finished job goes with --older-than, or a job with no end
    # time is never (or always) old
    now = time.time()
    old_done = _job(q, "done", now - 7200)
    new_failed = _job(q, "failed", now - 60)
    no_end = _job(q, "cancelled", None)
    os.utime(q._path(no_end.id), (now - 9000, now - 9000))
    _job(q, "queued")
    _job(q, "running")
    assert [j.id for j in q.cleanable(before=now - 3600)] == [old_done.id, no_end.id]
    assert [j.id for j in q.cleanable()] == [old_done.id, new_failed.id, no_end.id]


def test_a_failed_job_whose_retry_is_pending_is_not_cleanable(q):
    # bug: a failed attempt is deleted while its automatic retry is queued (or not yet made), losing the run it resumes
    now = time.time()
    first = _job(q, "failed", now, retries=2, run="20260101T000000Z-aaaaaaaa")
    q.add(["echo", "y"], "/tmp", None, None)  # unrelated, still queued
    retry = q.update(q.add(["echo", "x"], "/tmp", None, None).id, retry_of=first.id, attempt=1, retries=2)
    lone = _job(q, "failed", now, retries=1)  # its retry is not made yet: still pending
    done = _job(q, "done", 1.0)
    assert [j.id for j in q.cleanable()] == [done.id]
    q.update(retry.id, status="failed", ended=2.0, attempt=2)  # the last attempt the chain allows
    q.update(lone.id, attempt=1)
    assert [j.id for j in q.cleanable()] == [first.id, retry.id, lone.id, done.id]


def test_clear_only_deletes_the_named_jobs_still_cleanable_and_runs_no_remaining_job_needs(q, tmp_path):
    # bug: clear(only=) deletes a job that started again since the listing, a job it was not given, or a run a
    # remaining job still references
    runs = Runs(tmp_path / "home")
    for name in ("20260101T000000Z-aaaaaaaa", "20260101T000000Z-bbbbbbbb"):
        runs.work(name).mkdir(parents=True)
    a = _job(q, "done", 1.0, run="20260101T000000Z-aaaaaaaa")
    b = _job(q, "done", 1.0, run="20260101T000000Z-bbbbbbbb")
    _job(q, "failed", 1.0, run="20260101T000000Z-bbbbbbbb")  # not named: keeps run b
    restarted = _job(q, "done", 1.0)
    q.update(restarted.id, status="running")
    pending = _job(
        q, "failed", time.time(), retries=1
    )  # its retry is still to come: status alone is not enough
    q.log_path(a.id).write_text("log")
    assert q.clear(only={a.id, b.id, restarted.id, pending.id}) == 2
    assert {j.id for j in q.jobs()} == {restarted.id, b.id + 1, pending.id}
    assert not q.log_path(a.id).exists()
    assert not runs.work("20260101T000000Z-aaaaaaaa").exists()
    assert runs.work("20260101T000000Z-bbbbbbbb").is_dir()


def test_a_strict_read_raises_on_a_job_file_it_cannot_read_where_jobs_only_warns(q, capsys):
    # bug: a job of a newer dock ("paused") is skipped, so the run only it references is cleaned as a free run
    from hostkit.queue import UnreadableJob

    good = _job(q, "done", 1.0)
    bad = q._path(99)
    bad.write_text(
        '{"id": 99, "args": ["x"], "cwd": "/", "in_dir": null, "out_dir": null, "status": "paused"}'
    )
    assert [j.id for j in q.jobs()] == [good.id]
    with pytest.raises(UnreadableJob) as e:
        q.jobs(strict=True)
    assert e.value.path == bad


def test_an_old_failed_job_with_retries_left_is_cleanable_once_no_runner_holds_the_queue(q):
    # bug: a job a crashed runner (or an older dock) failed without queuing its retry stays "pending" forever, or a
    # fresh failure is cleaned before the running runner queues its retry
    now = time.time()
    stuck = _job(q, "failed", now - 1200, retries=2)
    fresh = _job(q, "failed", now - 60, retries=2)
    assert [j.id for j in q.cleanable()] == [stuck.id]
    with q.lock():
        assert [j.id for j in q.cleanable()] == []
    assert fresh.id not in {j.id for j in q.cleanable()}


def test_remove_finished_says_which_jobs_went_and_which_runs_were_busy(q, tmp_path):
    # bug: a job's run that is locked (being resumed) is reported as freed, or the caller cannot tell which listed
    # jobs went
    runs = Runs(tmp_path / "home")
    folder, lock = runs.new("20260101T000000Z-aaaaaaaa")
    a = _job(q, "done", 1.0, run="20260101T000000Z-aaaaaaaa")
    b = _job(q, "done", 1.0)
    try:
        gone, busy = q.remove_finished(only={a.id, b.id, 999})
    finally:
        lock.release()
    assert (gone, busy) == ({a.id, b.id}, {"20260101T000000Z-aaaaaaaa"})
    assert folder.is_dir()
