"""Queue.retry(auto=True) builds the next attempt of a chain; next_queued puts such a retry first."""

import tempfile
from pathlib import Path

import pytest
from hostkit import queue


@pytest.fixture
def q():
    return queue.Queue(Path(tempfile.mkdtemp(prefix="dock-qretry-")))


def _failed(q, retries, **kw):
    job = q.add(["a", "x"], "/w", "in", "out", retries=retries)
    return q.update(job.id, status="failed", exit=3, **kw)


def test_an_auto_retry_copies_the_job_and_extends_the_chain_ahead_of_the_queue(q):
    # bug: the retry loses the args or the retries count, forgets the chain's first job, or is not marked ahead
    first = _failed(q, 2)
    new, why = q.retry(first.id, auto=True)
    assert (new.args, new.cwd, new.in_dir, new.out_dir) == (["a", "x"], "/w", "in", "out")
    assert (new.retries, new.attempt, new.retry_of, new.ahead, new.status) == (2, 1, 1, True, "queued")
    assert why is None
    q.update(new.id, status="failed")
    again, _ = q.retry(new.id, auto=True)
    assert (again.attempt, again.retry_of) == (2, 1)


def test_an_auto_retry_with_no_retries_left_or_none_set_makes_no_job(q):
    # bug: the chain goes past its N (or a job with retries 0 is retried), found only inside the lock
    zero = _failed(q, 0)
    assert q.retry(zero.id, auto=True) == (None, None)
    one = _failed(q, 1)
    new, _ = q.retry(one.id, auto=True)
    q.update(new.id, status="failed")
    assert q.retry(new.id, auto=True) == (None, None)
    assert len(q.jobs()) == 3


def test_a_manual_retry_of_a_chains_last_job_starts_a_fresh_chain_not_ahead(q):
    # bug: a manual retry inherits attempt/retry_of/ahead, so it jumps the queue or has no retries left
    one = _failed(q, 1)
    auto, _ = q.retry(one.id, auto=True)
    q.update(auto.id, status="failed")
    new, _ = q.retry(auto.id)
    assert (new.retries, new.attempt, new.retry_of, new.ahead) == (1, 0, None, False)


def test_next_queued_prefers_an_ahead_job_over_a_lower_id_and_claim_next_follows(q):
    # bug: the retry waits behind older queued jobs
    one = _failed(q, 1)
    q.add(["b"], "/", None, None)
    new, _ = q.retry(one.id, auto=True)
    assert q.next_queued().id == new.id
    assert q.claim_next().id == new.id
    assert q.next_queued().id == 2
