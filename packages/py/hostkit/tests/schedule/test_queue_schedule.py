"""Queue jobs that belong to a schedule: the two new job fields, one job per turn, retries, claims and the lock."""

import json
import os
import time

import pytest

from hostkit import queue


@pytest.fixture
def q(tmp_path):
    return queue.Queue(tmp_path / "home")


def add(q, **kw):
    return q.add(["news"], "/w", None, None, **kw)


def rewrite(q, job_id, **fields):
    path = q._path(job_id)
    path.write_text(json.dumps(json.loads(path.read_text()) | fields))


def test_a_job_file_without_the_new_fields_loads(q):
    job = add(q)
    data = json.loads(q._path(job.id).read_text())
    del data["schedule"], data["turn"]
    q._path(job.id).write_text(json.dumps(data))
    [got] = q.jobs()
    assert (got.schedule, got.turn) == (None, None)


@pytest.mark.parametrize(
    "fields",
    [
        {"schedule": "1", "turn": 1},
        {"schedule": True, "turn": 1},
        {"schedule": 1, "turn": 0},
        {"schedule": 1, "turn": None},
    ],
)
def test_bad_schedule_fields_are_refused(q, fields):
    rewrite(q, add(q).id, **fields)
    assert q.jobs() == []


def test_the_same_turn_of_a_schedule_is_added_once(q):
    first = add(q, schedule=3, turn=1, snapshot="a")
    again = add(q, schedule=3, turn=1, snapshot="b")
    assert again == first
    assert [j.id for j in q.jobs()] == [first.id]
    assert add(q, schedule=3, turn=2).id != first.id


@pytest.mark.parametrize("pair", [{"schedule": 3}, {"turn": 1}])
def test_half_a_pair_is_refused(q, pair):
    with pytest.raises(ValueError):
        add(q, **pair)
    assert q.jobs() == []


def test_an_automatic_retry_stays_scheduled_and_a_manual_one_does_not(q):
    job = add(q, schedule=3, turn=1, retries=1)
    q.update(job.id, status="failed", ended=time.time())
    auto, _ = q.retry(job.id, auto=True)
    manual, _ = q.retry(job.id)
    assert (auto.schedule, auto.turn) == (3, 1)
    assert (manual.schedule, manual.turn) == (None, None)


def test_a_scheduled_claim_passes_over_hand_queued_jobs(q):
    add(q), add(q)
    mine = add(q, schedule=3, turn=1)
    assert q.next_queued(scheduled=True).id == mine.id
    assert q.claim_next(scheduled=True).id == mine.id
    assert q.claim_next(scheduled=True) is None
    assert q.claim_next().id == 1


def test_a_schedule_is_unfinished_until_its_chain_is(q):
    job = add(q, schedule=3, turn=1, retries=1)
    assert q.unfinished(3) and not q.unfinished(4)
    q.update(job.id, status="failed", ended=time.time())
    assert q.unfinished(3)  # its automatic retry is still to be made
    auto, _ = q.retry(job.id, auto=True)
    q.update(auto.id, status="done", ended=time.time())
    assert not q.unfinished(3)


@pytest.mark.parametrize("scheduled", [False, True])
def test_a_held_lock_says_whether_a_scheduled_runner_has_it(q, scheduled):
    with q.lock(scheduled=scheduled):
        with pytest.raises(queue.LockHeld) as e, q.lock():
            pass
    assert (e.value.pid, e.value.scheduled) == (os.getpid(), scheduled)
