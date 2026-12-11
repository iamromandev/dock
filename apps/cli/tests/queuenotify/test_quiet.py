"""`dock queue run --quiet` turns the notifications off and nothing else."""

import pytest
from queuekit import add, call, new_store, scripted


@pytest.fixture
def store():
    return new_store()


@pytest.mark.parametrize("flags", [["--quiet"], ["--watch", "--quiet"], ["--quiet", "--watch"]])
def test_quiet_posts_nothing_in_any_flag_order_and_still_prints_the_end_lines(store, notified, flags):
    # bug: a flag order is not accepted, --quiet is ignored under --watch, or it also hides the end lines
    add(store, "a", "bad")

    def sleep(seconds):
        raise KeyboardInterrupt

    code, out, _ = call(store, ["run", *flags], runner=scripted(bad=1), sleep=sleep)
    assert code == (130 if "--watch" in flags else 0)
    assert notified == []
    assert " done in " in out and "== job 2 failed (exit 1): no output\n" in out


@pytest.mark.parametrize(
    "flags", [["--quiet", "--quiet"], ["--watch", "--watch"], ["--loud"], ["--quiet", "x"]]
)
def test_a_repeated_or_unknown_run_flag_is_a_usage_error(store, notified, flags):
    # bug: a repeated flag is silently accepted, or an unknown one runs the queue
    q = add(store, "a")
    code, out, err = call(store, ["run", *flags], runner=scripted())
    assert (code, out, "dock queue run [--watch] [--quiet]" in err, q.jobs()[0].status) == (
        2,
        "",
        True,
        "queued",
    )
    assert notified == []
