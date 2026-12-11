"""`dock queue run` posts a desktop notification for each job that finishes, best effort."""

import pytest
from hostkit import notify
from hostkit.queue import Queue
from queuekit import add, call, new_store, scripted


@pytest.fixture
def store():
    return new_store()


def test_each_finished_job_is_notified_once_with_its_sanitized_label(store, notified):
    # bug: a job is notified twice or not at all, the title lacks the id or outcome, or the body is raw text
    q = Queue(store.home)
    q.add(["ok", "\x1b[2Jx"], "/", None, None)
    q.add(["bad"], "/", None, None)
    call(store, ["run"], runner=scripted(bad=(3, "boom")))
    jobs = notified[:2]
    assert jobs == [("dock queue: job 1 done", "ok \ufffd[2Jx"), ("dock queue: job 2 failed", "bad")]


def test_a_cancelled_job_is_not_notified(store, notified):
    # bug: Ctrl-C posts a "failed" notification for the job it cancelled
    add(store, "stop")
    code, _, _ = call(store, ["run"], runner=scripted(stop=KeyboardInterrupt()))
    assert (code, notified) == (130, [])


@pytest.mark.parametrize("how", ["raises", "false"])
def test_a_notifier_that_fails_changes_nothing_and_is_called_after_the_end_is_recorded(
    store, monkeypatch, how
):
    # bug: a broken notifier fails the queue or stops the next job, or the job is still "running" when it is told
    q = add(store, "a", "b")
    seen = []

    def desktop(title, body, **kw):
        seen.append((title, [j.status for j in q.jobs()]))
        if how == "raises":
            raise RuntimeError("no display")
        return False

    monkeypatch.setattr(notify, "desktop", desktop)
    code, out, err = call(store, ["run"], runner=scripted())
    assert (code, err) == (0, "")
    assert out.count(" done in ") == 2
    assert [t for t, _ in seen[:2]] == ["dock queue: job 1 done", "dock queue: job 2 done"]
    assert seen[0][1] == ["done", "queued"] and seen[1][1] == ["done", "done"]
