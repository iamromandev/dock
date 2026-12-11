"""`dock queue run` posts one summary when the queue runs out (again after each idle period under --watch)."""

import pytest
from queuekit import add, call, new_store, scripted


@pytest.fixture
def store():
    return new_store()


@pytest.mark.parametrize(
    "names, title",
    [
        (["a", "bad", "c"], "dock queue: 2 done, 1 failed"),
        (["a", "b", "c"], "dock queue: 3 done"),
        (["bad"], "dock queue: 1 failed"),
    ],
)
def test_the_summary_counts_done_and_failed_and_leaves_out_a_zero(store, notified, names, title):
    # bug: the tally is off, a "0 failed" part shows, or the summary comes before the last job's notification
    add(store, *names)
    call(store, ["run"], runner=scripted(bad=1))
    assert notified[-1] == (title, "queue empty") and len(notified) == len(names) + 1


def test_an_empty_queue_posts_no_summary(store, notified):
    # bug: "0 done" is announced for a run that had nothing to do
    assert call(store, ["run"], runner=scripted())[0] == 0
    assert notified == []


def test_watch_posts_a_summary_per_busy_period_and_none_for_an_idle_one(store, notified):
    # bug: counts carry over to the next period, a summary is posted per poll, or idle polls are announced
    q = add(store, "a", "b")
    naps = []

    def sleep(seconds):
        naps.append(seconds)
        if len(naps) == 1:
            q.add(["c"], "/", None, None)
        if len(naps) == 4:
            raise KeyboardInterrupt

    code, _, _ = call(store, ["run", "--watch"], runner=scripted(), sleep=sleep)
    summaries = [n for n in notified if n[1].startswith("queue empty")]
    assert code == 130
    assert summaries == [
        ("dock queue: 2 done", "queue empty, waiting"),
        ("dock queue: 1 done", "queue empty, waiting"),
    ]
