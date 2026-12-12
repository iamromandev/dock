"""`dock queue run` retries a failed job with retries left: a new job, run first after a 30 s wait, one notification."""

import signal

import pytest
from hostkit.queue import Queue
from retrykit import Sleeps, add_jobs, call, new_store, scripted
from src.commands import queue as cli_queue
from src.commands.queue import RETRY_WAIT, Stopped, _NotStarted


@pytest.fixture
def store():
    return new_store()


def _statuses(q):
    return [(j.id, j.status, j.attempt) for j in q.jobs()]


def test_a_failed_job_is_retried_as_a_new_job_after_a_wait_and_only_the_final_outcome_counts(store, notified):
    # bug: no new job, wrong fields on it, no wait, an end line without the retry text, or the failed first
    # attempt notified/counted
    q = add_jobs(store, "a", retries=1)
    sleeps, runner = Sleeps(), scripted(3)
    code, out, _ = call(store, ["run"], runner=runner, sleep=sleeps)
    assert code == 0 and sleeps.waits == [30.0]
    first, second = q.jobs()
    assert (first.status, first.exit) == ("failed", 3)
    assert (second.args, second.retries, second.attempt, second.retry_of, second.status) == (
        ["a"],
        1,
        1,
        1,
        "done",
    )
    assert "== job 1: a (retries 1)\n" in out
    assert "== job 1 failed (exit 3): boom; retrying as job 2 (1 of 1) in 30s\n" in out
    assert "== job 2: a (retry 1 of 1 of job 1)\n" in out and "waiting" not in out
    assert (
        q.log_path(1)
        .read_text()
        .endswith("== job 1 failed (exit 3): boom; retrying as job 2 (1 of 1) in 30s\n")
    )
    assert [t for t, _ in notified] == ["dock queue: job 2 done", "dock queue: 1 done"]


def test_a_chain_that_always_fails_makes_exactly_n_plus_one_attempts_and_one_failure_notice(store, notified):
    # bug: the chain runs past N, waits the wrong number of times, or notifies every failed attempt
    q = add_jobs(store, "a", retries=2)
    sleeps, runner = Sleeps(), scripted(1, 1, 1, 1)
    code, out, _ = call(store, ["run"], runner=runner, sleep=sleeps)
    assert code == 0 and len(runner.calls) == 3 and sleeps.waits == [30.0, 30.0]
    assert _statuses(q) == [(1, "failed", 0), (2, "failed", 1), (3, "failed", 2)]
    assert "== job 3 failed (exit 1): boom\n" in out and "retrying as job 4" not in out
    assert [t for t, _ in notified] == ["dock queue: job 3 failed", "dock queue: 1 failed"]


@pytest.mark.parametrize(
    "how",
    [
        "no retries set",
        "ctrl-c",
        "oserror",
        "not started",
        "recheck failed",
        "retry not saved",
    ],
)
def test_a_job_that_did_not_run_to_a_non_zero_exit_is_never_retried(store, monkeypatch, how):
    # bug: a retries setting makes Ctrl-C, a missing folder, a refused flow or retries 0 spawn a retry; or a failure
    # that queues no retry is not marked final, so `dock clean` waits for a retry that never comes
    q = Queue(store.home)
    kind = {} if not how.startswith(("not", "recheck")) else {"kind": "flow", "grants": [], "snapshot": "x"}
    q.add(
        ["flow", "run"] if kind else ["a"],
        "/",
        None,
        None,
        retries=0 if how == "no retries set" else 2,
        **kind,
    )
    runner = scripted(
        {"ctrl-c": KeyboardInterrupt(), "oserror": FileNotFoundError(2, "No such file")}.get(how, 1)
    )
    monkeypatch.setattr(cli_queue, "_recheck", lambda s, j: "changed" if how == "recheck failed" else None)

    def plan(q, store, job):
        raise _NotStarted("cannot save")

    if how == "not started":
        monkeypatch.setattr(cli_queue, "_plan_run", plan)
    if how == "retry not saved":
        monkeypatch.setattr(
            Queue, "retry", lambda self, *a, **kw: (_ for _ in ()).throw(OSError("disk full"))
        )
    sleeps = Sleeps()
    code, _, _ = call(store, ["run"], runner=runner, sleep=sleeps)
    assert code == (130 if how == "ctrl-c" else 0)
    assert len(q.jobs()) == 1 and sleeps.waits == []
    assert [j.id for j in q.cleanable()] == [1]


def test_a_retry_runs_before_older_queued_jobs(store):
    # bug: the retry goes to the back of the queue behind job 2
    add_jobs(store, "a", retries=1)
    q = add_jobs(store, "b")
    runner = scripted(1)
    call(store, ["run"], runner=runner, sleep=Sleeps())
    assert [argv[-1] for argv in runner.calls] == ["a", "a", "b"]
    assert [j.id for j in q.jobs()] == [1, 2, 3]


def test_a_job_added_during_the_wait_is_saved_and_runs_after_the_retry(store):
    # bug: the wait holds the queue lock, so an add blocks or is lost
    q = add_jobs(store, "a", retries=1)
    sleeps = Sleeps(during=lambda: add_jobs(store, "late"))
    runner = scripted(1)
    call(store, ["run"], runner=runner, sleep=sleeps)
    assert [argv[-1] for argv in runner.calls] == ["a", "a", "late"]
    assert [j.status for j in q.jobs()] == ["failed", "done", "done"]


def test_a_retry_cancelled_before_it_is_claimed_costs_no_wait(store):
    # bug: the wait is taken right after the failure, so a cancelled retry still cost 30 s
    q = add_jobs(store, "a", retries=1)
    q.update(1, status="failed", exit=1)
    retry, _ = q.retry(1, auto=True)
    q.cancel(retry.id)
    add_jobs(store, "b")
    sleeps, runner = Sleeps(), scripted()
    call(store, ["run"], runner=runner, sleep=sleeps)
    assert [argv[-1] for argv in runner.calls] == ["b"] and sleeps.waits == []


def _flow_job(store, monkeypatch, check):
    q = Queue(store.home)
    q.add(
        ["flow", "run"], "/", None, None, kind="flow", grants=[], snapshot="x", label="flow run f", retries=1
    )
    monkeypatch.setattr(cli_queue, "_recheck", lambda s, j: None)
    monkeypatch.setattr(cli_queue, "_run_check", check)
    return q


def test_a_flow_retry_resumes_the_kept_run_from_the_step_that_broke(store, monkeypatch):
    # bug: the automatic retry restarts the flow instead of `flow resume`, or loses the step in the start line
    q = _flow_job(store, monkeypatch, lambda q, s, job: (3, None))
    runner = scripted(1)
    code, out, _ = call(store, ["run"], runner=runner, sleep=Sleeps())
    first, second = q.jobs()
    assert code == 0 and runner.calls[1][-4:] == ["flow", "resume", "--yes", first.run]
    assert second.resume and second.resume_from == 3
    assert "== job 2: flow run f (retry 1 of 1 of job 1) (resume from step 3)\n" in out


def test_a_flow_retry_whose_run_is_gone_starts_over_and_says_why(store, monkeypatch):
    # bug: the retry starts over silently, or tries to resume a run that is gone
    q = _flow_job(store, monkeypatch, lambda q, s, job: (None, "its run is gone"))
    runner = scripted(1)
    code, out, _ = call(store, ["run"], runner=runner, sleep=Sleeps())
    assert code == 0 and "starting over: its run is gone\n" in out
    assert "resume" not in runner.calls[1] and q.jobs()[1].status == "done"


def test_a_retry_that_cannot_be_queued_is_a_final_failure_and_the_queue_goes_on(store, monkeypatch, notified):
    # bug: a failing q.retry crashes the runner, or leaves "retrying" in the line, or skips notice and count
    q = add_jobs(store, "a", retries=1)
    add_jobs(store, "b")

    def broken(*a, **kw):
        raise OSError("disk full")

    monkeypatch.setattr(Queue, "retry", broken)
    runner = scripted(1)
    code, out, _ = call(store, ["run"], runner=runner, sleep=Sleeps())
    assert code == 0 and [argv[-1] for argv in runner.calls] == ["a", "b"]
    assert "== job 1 failed (exit 1): boom\n" in out and "retrying" not in out
    assert [t for t, _ in notified] == [
        "dock queue: job 1 failed",
        "dock queue: job 2 done",
        "dock queue: 1 done, 1 failed",
    ]
    assert [j.status for j in q.jobs()] == ["failed", "done"]


def test_a_retry_found_after_a_runner_crash_waits_again_and_says_so(store):
    # bug: only a retry made by this runner waits, or the restart wait is silent
    q = add_jobs(store, "a", retries=1)
    q.update(1, status="failed", exit=1)
    q.retry(1, auto=True)
    sleeps, runner = Sleeps(), scripted()
    _, out, _ = call(store, ["run"], runner=runner, sleep=sleeps)
    assert sleeps.waits == [RETRY_WAIT] and len(runner.calls) == 1
    assert out.startswith("== waiting 30s before retry job 2\n")


@pytest.mark.parametrize("sig", [None, signal.SIGTERM, signal.SIGHUP])
def test_ctrl_c_or_a_stop_signal_during_the_wait_exits_130_and_leaves_the_retry_queued(store, sig):
    # bug: an interrupted wait loses the retry, marks it cancelled, swallows Stopped or exits 0
    q = add_jobs(store, "a", retries=1)

    def stop():
        raise KeyboardInterrupt if sig is None else Stopped(sig)

    code, _, _ = call(store, ["run"], runner=scripted(1), sleep=Sleeps(during=stop))
    assert code == 130
    assert [(j.id, j.status) for j in q.jobs()] == [(1, "failed"), (2, "queued")]


def test_under_watch_the_summary_waits_until_the_retry_chain_has_ended(store, notified):
    # bug: the queue counts as empty while a retry is pending, so the summary comes early
    add_jobs(store, "a", retries=1)
    during_wait = []
    calls = []

    def sleep(seconds):
        calls.append(seconds)
        if len(calls) == 1:
            during_wait.extend(t for t, _ in notified)
        else:
            raise KeyboardInterrupt

    assert call(store, ["run", "--watch"], runner=scripted(1), sleep=sleep)[0] == 130
    assert during_wait == []
    assert [t for t, _ in notified] == ["dock queue: job 2 done", "dock queue: 1 done"]


def test_a_failure_reason_with_escapes_reaches_neither_the_terminal_nor_the_log_raw(store):
    # bug: the retrying end line carries the child's control characters
    q = add_jobs(store, "a", retries=1)

    codes = [1, 0]

    def runner(argv, cwd, emit, on_start, **env):
        on_start(1)
        emit("bad \x1b[31mred\x07\n")
        return codes.pop(0)

    _, out, _ = call(store, ["run"], runner=runner, sleep=Sleeps())
    ends = [ln for ln in out.splitlines() + q.log_path(1).read_text().splitlines() if "retrying as" in ln]
    assert len(ends) == 2 and not any(c in ln for ln in ends for c in "\x1b\x07")
