"""`dock schedule list` and `rm`, and the results the queue records for a schedule."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "tests" / "queueretry"))

import contextlib
import io
from datetime import datetime

import pytest
from hostkit.queue import Queue
from hostkit.schedule import Schedules
from hostkit.timing import Timing
from retrykit import call, new_store, scripted
from src.commands.schedule import cmd_schedule

DAILY = Timing("daily", minute=450)


def at(day, hour, minute=0):
    return datetime(2026, 12, day, hour, minute).timestamp()  # local time, as the command reads it


def schedule(store, args, now=None):
    now = at(21, 12) if now is None else now
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cmd_schedule(store, args, now=now)
    return code, out.getvalue(), err.getvalue()


def due_job(store, timing=DAILY):
    """A schedule made on the 20th, and the job it became on the 21st with the agent on."""
    schedules = Schedules(store.home)
    schedules.add(timing, ["news", "a\x1b[2J"], "/", None, None, now=at(20, 12))
    schedules.switch_on(Queue(store.home), "dock", at(20, 12))
    [job] = schedules.enqueue_due(Queue(store.home), at(21, 8))
    return schedules, job


def row(store, **kw):
    return schedule(store, ["list"], **kw)[1].splitlines()[1]


def test_queue_list_shows_the_schedule_of_a_job():
    store = new_store()
    Queue(store.home).add(["news"], "/", None, None, retries=1, schedule=3, turn=1)
    assert call(store, ["list"])[1].endswith("news (schedule 3) (retries 1)\n")


def test_list_of_an_empty_home_creates_nothing():
    store = new_store()
    assert schedule(store, ["list"])[:2] == (0, "agent: off\nno schedules\n")
    assert list(Path(store.home).iterdir()) == []


def test_list_shows_timing_label_next_run_and_never_run():
    store = new_store()
    Schedules(store.home).add(DAILY, ["news", "a\x1b[2J"], "/", None, None, now=at(20, 12))
    out = schedule(store, ["list"])[1]
    assert out.startswith("agent: off\n") and "\x1b" not in out
    assert " ".join(row(store).split()) == "1 daily 07:30 news a\ufffd[2J next Tue 22 Dec 07:30 never run"


def test_the_live_status_of_the_newest_job_is_shown_unless_the_turn_was_skipped():
    store = new_store()
    schedules, job = due_job(store)
    Queue(store.home).update(job.id, status="running")
    assert row(store).endswith("job 1 running")
    schedules.enqueue_due(Queue(store.home), at(22, 8))
    assert row(store, now=at(22, 9)).endswith("skipped")


@pytest.mark.parametrize("codes, status", [((0,), "done"), ((1,), "failed")])
def test_the_result_is_kept_after_the_job_is_cleared(codes, status):
    store = new_store()
    due_job(store)
    call(store, ["run", "--quiet"], runner=scripted(*codes))
    call(store, ["clear"])
    assert Queue(store.home).jobs() == []
    assert row(store).endswith(f"job 1 {status}")


def test_a_cancelled_queued_job_is_recorded():
    store = new_store()
    due_job(store)
    call(store, ["cancel", "1"])
    call(store, ["clear"])
    assert row(store).endswith("job 1 cancelled")


def test_a_result_that_cannot_be_recorded_does_not_fail_the_job(monkeypatch):
    store = new_store()
    due_job(store)

    def broken(*_):
        raise OSError("disk full")

    monkeypatch.setattr(Schedules, "record_result", broken)
    assert call(store, ["run", "--quiet"], runner=scripted(0))[0] == 0
    assert Queue(store.home).jobs()[0].status == "done"


def test_an_at_time_that_passed_while_the_agent_was_off_is_missed():
    store = new_store()
    Schedules(store.home).add(Timing("at", minute=450), ["news"], "/", None, None, now=at(20, 12))
    assert row(store).split()[-3:] == ["next", "-", "missed"]


def test_rm_during_a_run_names_the_job_which_finishes():
    store = new_store()
    due_job(store)
    seen = []

    def runner(argv, cwd, emit, on_start, **kw):
        seen.append(schedule(store, ["rm", "1"]))
        return 0

    call(store, ["run", "--quiet"], runner=runner)
    assert seen == [(0, "removed schedule 1\njob 1 is running and keeps going\n", "")]
    assert Queue(store.home).jobs()[0].status == "done"
    assert Schedules(store.home).all() == []


@pytest.mark.parametrize(
    "args, code", [(["rm", "99"], 1), (["rm", "x"], 2), (["rm", "0"], 2), (["rm", "9" * 5000], 2)]
)
def test_rm_of_an_unknown_or_bad_id_fails(args, code):
    store = new_store()
    assert schedule(store, args)[0] == code
    assert list(Path(store.home).iterdir()) == []


def test_rm_deletes_a_damaged_schedule():
    store = new_store()
    Schedules(store.home).add(DAILY, ["news"], "/", None, None, now=at(20, 12))
    (Path(store.home) / "schedule" / "1.json").write_text("{")
    assert schedule(store, ["rm", "1"])[:2] == (0, "removed schedule 1\n")
    assert not (Path(store.home) / "schedule" / "1.json").exists()
