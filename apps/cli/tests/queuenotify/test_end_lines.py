"""`dock queue run` ends each job with a line, on the terminal and in the job's log."""

import io
import re

import pytest
from queuekit import add, call, new_store, scripted
from hostkit import notify
from hostkit.queue import Queue
from src.commands import queue as cli_queue
from src.commands.queue import _NotStarted


@pytest.fixture
def store():
    return new_store()


def test_a_done_and_a_failed_job_each_end_with_a_line_in_the_output_and_the_log(store):
    # bug: no end line, a wrong status word or code, the last output line missing from the reason, or the
    # line only on the terminal and not in the log
    q = add(store, "ok", "bad", "esc")
    code, out, _ = call(store, ["run"], runner=scripted(bad=(3, "boom"), esc=(4, "x\x1b[31mred\x07")))
    assert code == 0
    assert "\x1b" not in out and "\x07" not in out
    last = q.log_path(3).read_text().splitlines()[-1]  # the end line is sanitized in the log too
    assert last.startswith("== job 3 failed (exit 4): x") and not any(ord(c) < 32 for c in last)
    assert re.search(r"^== job 1 done in \d+s$", out, re.M)
    assert "== job 2 failed (exit 3): boom\n" in out
    assert re.fullmatch(r"== job 1 done in \d+s\n", q.log_path(1).read_text())
    assert q.log_path(2).read_text().endswith("boom\n== job 2 failed (exit 3): boom\n")


def test_a_flow_that_fails_its_recheck_gets_the_reason_line_then_a_failed_end_line(store, monkeypatch):
    # bug: the end line is missing for a job that never started, or comes before the existing reason line
    q = Queue(store.home)
    q.add(["flow", "run"], "/", None, None, kind="flow", grants=[], snapshot="x", label="flow run f")
    reason = "the flow's plugins changed; add it again"
    monkeypatch.setattr(cli_queue, "_recheck", lambda store, job: reason)
    code, out, err = call(store, ["run"], runner=scripted())
    assert code == 0 and f"dock: queue: job 1: {reason}\n" in err
    assert f"== job 1 failed (exit 1): {reason}\n" in out
    assert not q.log_path(1).exists()


def test_a_ctrl_c_gives_no_end_line_and_a_crashed_runner_fails_the_job_with_one(store):
    # bug: a cancelled job reports "failed", or an OSError from the runner (exit 127) ends without a line
    q = add(store, "stop")
    code, out, _ = call(store, ["run"], runner=scripted(stop=KeyboardInterrupt()))
    assert (code, q.jobs()[0].status) == (130, "cancelled")
    assert not re.search(r"^== job \d+ (done|failed)", out, re.M)
    q = add(store, "gone", "bug")
    code, out, err = call(
        store, ["run"], runner=scripted(gone=FileNotFoundError(2, "No such file"), bug=RuntimeError("bad"))
    )
    assert code == 0 and "== job 2 failed (exit 127): No such file\n" in out
    assert "== job 3 failed (exit ?): RuntimeError: bad\n" in out


@pytest.mark.parametrize("error", [_NotStarted("cannot save"), RuntimeError("bug")])
def test_a_flow_that_fails_before_its_run_starts_gets_an_end_line_a_notification_and_no_log(
    store, notified, monkeypatch, error
):
    # bug: a flow job failing in _plan_run ends silently, or its end line creates a log for a run that never began
    q = Queue(store.home)
    q.add(["flow", "run"], "/", None, None, kind="flow", grants=[], snapshot="x", label="flow run f")
    monkeypatch.setattr(cli_queue, "_recheck", lambda store, job: None)

    def plan(q, store, job):
        raise error

    monkeypatch.setattr(cli_queue, "_plan_run", plan)
    code, out, _ = call(store, ["run"], runner=scripted())
    status = "(exit 1): cannot save" if isinstance(error, _NotStarted) else "(exit ?): RuntimeError: bug"
    assert code == 0 and f"== job 1 failed {status}\n" in out
    assert notified[0][0] == "dock queue: job 1 failed" and not q.log_path(1).exists()


class _Out(io.StringIO):
    """A stdout whose write of job 1's end line fails with `error`."""

    def __init__(self, error):
        super().__init__()
        self.error = error

    def write(self, text):
        if text.startswith("== job 1 done"):
            raise self.error
        return super().write(text)


@pytest.mark.parametrize(
    "error, jobs, posted",
    [
        (OSError(5, "I/O error"), 2, 3),  # dropped: both jobs run, summary included
        (BrokenPipeError(), 1, 1),  # closed pipe: job 1 notified, the runner stops, no summary
    ],
)
def test_an_end_line_that_cannot_be_written_is_dropped_and_the_job_still_counts_once(
    store, notified, error, jobs, posted
):
    # bug: the write error fails a done job (a second end line, a "failed" tally, a stderr line) or stops the queue
    q = add(store, "a", "b")
    code, out, err = call(store, ["run"], out=_Out(error), runner=scripted())
    assert (code, err) == (0, "")
    assert [j.status for j in q.jobs()] == ["done", "done" if jobs == 2 else "queued"]
    assert len(notified) == posted and notified[0][0] == "dock queue: job 1 done"
    assert all("failed" not in t for t, _ in notified)


def test_a_notifier_interrupted_by_ctrl_c_exits_130_with_the_job_done_and_the_rest_queued(store, monkeypatch):
    # bug: a Ctrl-C in the notifier cancels the job that had already finished, or starts the next one
    q = add(store, "a", "b")

    def desktop(title, body, **kw):
        raise KeyboardInterrupt

    monkeypatch.setattr(notify, "desktop", desktop)
    code, _, _ = call(store, ["run"], runner=scripted())
    assert (code, [j.status for j in q.jobs()]) == (130, ["done", "queued"])
