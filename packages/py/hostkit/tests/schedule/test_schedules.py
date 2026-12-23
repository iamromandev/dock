"""The schedule store: saved schedules and the queue jobs their due times become. `now` is always passed in."""

import fcntl
import json
import os
import stat
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from hostkit.queue import Queue
from hostkit.schedule import AgentState, Schedules
from hostkit.timing import Timing

BERLIN = ZoneInfo("Europe/Berlin")
DAILY = Timing("daily", minute=450)
EVERY = Timing("every", seconds=300)


def at(day, hour, minute=0):
    return datetime(2026, 12, day, hour, minute, tzinfo=BERLIN).timestamp()


@pytest.fixture
def home(tmp_path):
    return tmp_path / "home"


@pytest.fixture
def store(home):
    return Schedules(home, tz=BERLIN)


@pytest.fixture
def q(home):
    return Queue(home)


def switch(home, on=True):
    (home / "schedule").mkdir(parents=True, exist_ok=True)
    (home / "schedule" / "agent.json").write_text(json.dumps({"on": on, "exe": "dock", "last_check": None}))


def add(store, timing=DAILY, now=None, **kw):
    now = at(20, 12) if now is None else now
    return store.add(timing, ["news"], "/w", None, None, now=now, **kw)


def test_three_missed_days_give_one_job_and_the_next_normal_time(home, store, q):
    switch(home)
    add(store, retries=2, label="digest")
    [job] = store.enqueue_due(q, at(23, 12))
    assert (job.args, job.cwd, job.retries, job.label, job.schedule, job.turn) == (
        ["news"],
        "/w",
        2,
        "digest",
        1,
        1,
    )
    q.update(job.id, status="done")
    assert store.enqueue_due(q, at(24, 7, 29)) == []
    assert len(store.enqueue_due(q, at(24, 7, 30))) == 1


def test_a_turn_is_skipped_while_the_last_job_is_unfinished(home, store, q):
    switch(home)
    s = add(store, EVERY, now=1000.0)
    store.enqueue_due(q, 1300.0)
    assert store.enqueue_due(q, 1600.0) == []
    [got] = store.all()
    assert (got.id, got.last, got.since, got.turn) == (s.id, {"kind": "skipped"}, 1600.0, 1)


def test_schedules_due_together_are_added_by_due_time_then_id(home, store, q):
    switch(home)
    add(store, Timing("daily", minute=480))
    add(store, DAILY)
    add(store, DAILY)
    assert [j.schedule for j in store.enqueue_due(q, at(21, 9))] == [2, 3, 1]


def test_the_jobs_are_read_once_however_many_schedules_are_due_and_not_when_none_is(home, store, q, monkeypatch):
    switch(home)
    for _ in range(3):
        add(store, EVERY, now=1000.0)
    q.add(["news"], "/w", None, None, schedule=2, turn=1)
    store.record_result(2, 1, "queued")
    data = json.loads((home / "schedule" / "2.json").read_text())
    (home / "schedule" / "2.json").write_text(json.dumps(data | {"turn": 1}))
    reads, real = [], Queue.jobs

    def jobs(self, *args, **kw):
        reads.append(1)
        return real(self, *args, **kw)

    monkeypatch.setattr(Queue, "jobs", jobs)
    assert (store.enqueue_due(q, 1200.0), len(reads)) == ([], 0)
    assert [(j.id, j.schedule) for j in store.enqueue_due(q, 1300.0)] == [(2, 1), (3, 3)]
    assert len(reads) == 1
    assert [s.last["kind"] for s in store.all()] == ["job", "skipped", "job"]


def test_nothing_is_added_while_the_agent_is_off(home, store, q):
    add(store)
    assert store.enqueue_due(q, at(23, 12)) == []
    switch(home, on=False)
    assert store.enqueue_due(q, at(23, 12)) == []
    assert q.jobs() == []


def test_switching_on_drops_passed_times_and_marks_a_passed_at_schedule(home, store, q):
    add(store, DAILY)
    add(store, Timing("at", minute=450))
    store.switch_on(q, "/bin/dock", at(23, 12))
    assert store.agent() == AgentState(True, "/bin/dock", None)
    assert store.enqueue_due(q, at(23, 13)) == []
    daily, once = store.all()
    assert (daily.missed, once.missed) == (False, True)
    assert [j.schedule for j in store.enqueue_due(q, at(24, 8))] == [daily.id]


def test_switching_on_again_only_saves_the_new_path(store, q):
    add(store)
    store.switch_on(q, "old", at(20, 12))
    store.switch_on(q, "new", at(23, 12))
    assert (store.agent().exe, store.all()[0].since) == ("new", at(20, 12))


def test_a_check_does_not_undo_off(store, q):
    add(store)
    store.switch_on(q, "dock", at(20, 12))
    store.switch_off()
    store.checked(5.0)
    assert store.agent() == AgentState(False, "dock", 5.0)


@pytest.mark.parametrize("timing, step", [(DAILY, "_save"), (Timing("at", minute=450), "_delete")])
def test_a_job_of_a_killed_check_is_taken_over_when_switched_on(store, q, monkeypatch, timing, step):
    add(store, timing)
    store.switch_on(q, "dock", at(20, 12))

    def killed(*_):
        raise KeyboardInterrupt

    with monkeypatch.context() as m, pytest.raises(KeyboardInterrupt):
        m.setattr(store, step, killed)
        store.enqueue_due(q, at(21, 8))
    [job] = q.jobs()
    q.update(job.id, status="done", created=at(21, 8))
    store.switch_off()
    store.switch_on(q, "dock", at(21, 9))
    if step == "_delete":
        assert store.all() == []
    else:
        assert store.all()[0].last == {"kind": "job", "job": job.id, "status": "done"}
        assert [j.turn for j in store.enqueue_due(q, at(22, 8))] == [2]


def test_a_schedule_marked_as_looked_at_stays_so(store):
    s = add(store)
    store.mark_looked(s.id)
    assert store.all()[0].looked


def test_a_queued_at_schedule_is_removed_and_the_job_keeps_the_approved_flow(home, store, q):
    switch(home)
    add(store, Timing("at", minute=450), kind="flow", grants=["p 1"], snapshot="[[step]]\n")
    [job] = store.enqueue_due(q, at(21, 8))
    assert (job.kind, job.grants, job.args[-1]) == ("flow", ["p 1"], str(q.snapshot_path(job.id)))
    assert q.snapshot_path(job.id).read_text() == "[[step]]\n"
    assert store.all() == []
    assert not (home / "schedule" / "1.flow.toml").exists()


@pytest.mark.parametrize("timing, step", [(DAILY, "_save"), (Timing("at", minute=450), "_delete")])
def test_a_kill_after_adding_the_job_still_gives_one_job(home, store, q, monkeypatch, timing, step):
    switch(home)
    add(store, timing)

    def killed(*_):
        raise KeyboardInterrupt

    with monkeypatch.context() as m, pytest.raises(KeyboardInterrupt):
        m.setattr(store, step, killed)
        store.enqueue_due(q, at(21, 8))
    store.enqueue_due(q, at(21, 8, 1))
    assert len(q.jobs()) == 1
    assert [(s.turn, s.last["kind"]) for s in store.all()] == ([(1, "job")] if step == "_save" else [])


def test_a_clock_that_was_far_ahead_restarts_the_interval(home, store, q):
    switch(home)
    add(store, EVERY, now=at(28, 12))
    assert store.enqueue_due(q, at(21, 12)) == []
    assert (store.all()[0].since, store.all()[0].created) == (at(21, 12), at(21, 12))
    assert len(store.enqueue_due(q, at(21, 12, 5))) == 1


def test_a_missing_flow_copy_gives_a_job_with_an_empty_copy(home, store, q):
    switch(home)
    s = add(store, kind="flow", snapshot="x")
    store.snapshot_path(s.id).unlink()
    [job] = store.enqueue_due(q, at(21, 8))
    assert q.snapshot_path(job.id).read_text() == ""


def test_the_lock_is_held_while_a_job_is_added(home, store, q, monkeypatch):
    switch(home)
    add(store)
    real, tried = q.add, []

    def adding(*args, **kwargs):
        fd = os.open(home / "schedule" / "lock", os.O_WRONLY)
        try:
            with pytest.raises(BlockingIOError):
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            tried.append(True)
        finally:
            os.close(fd)
        return real(*args, **kwargs)

    monkeypatch.setattr(q, "add", adding)
    store.enqueue_due(q, at(21, 8))
    assert tried == [True]


@pytest.mark.parametrize("damaged", [False, True])
def test_remove_deletes_even_a_damaged_schedule(home, store, damaged):
    s = add(store, kind="flow", snapshot="x")
    if damaged:
        (home / "schedule" / f"{s.id}.json").write_text("{")
    assert store.remove(s.id) is True
    assert not list((home / "schedule").glob(f"{s.id}.*"))
    assert store.remove(s.id) is False


def test_the_last_result_is_recorded_and_a_removed_schedule_is_left_alone(store):
    s = add(store)
    store.record_result(s.id, 12, "done")
    assert store.all()[0].last == {"kind": "job", "job": 12, "status": "done"}
    assert store.remove(s.id)
    store.record_result(s.id, 12, "failed")
    assert store.all() == []
    assert add(store).id == s.id + 1


@pytest.mark.parametrize(
    "damage",
    [
        {"timing": {"kind": "weekly", "minute": 450, "days": [], "seconds": None}},
        {"args": "news"},
        {"since": "0"},
        {"kind": "job"},
        {"retries": 6},
    ],
)
def test_an_unreadable_file_is_warned_about_and_the_others_still_run(home, store, q, capsys, damage):
    switch(home)
    add(store)
    add(store)
    path = home / "schedule" / "1.json"
    path.write_text(json.dumps(json.loads(path.read_text()) | damage))
    assert [j.schedule for j in store.enqueue_due(q, at(21, 8))] == [2]
    assert "1.json" in capsys.readouterr().err


def test_files_are_private(home, store):
    add(store, kind="flow", snapshot="x")
    folder = home / "schedule"
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    assert {stat.S_IMODE(p.stat().st_mode) for p in folder.iterdir()} == {0o600}


def test_reading_an_empty_home_creates_nothing(home, store):
    assert store.all() == []
    assert store.remove(1) is False
    store.record_result(1, 1, "done")
    store.mark_looked(1)
    store.switch_off()
    store.checked(1.0)
    assert store.agent() == AgentState(False, "", None)
    assert not home.exists()


def test_switching_on_an_empty_home_makes_a_private_folder(home, store, q):
    store.switch_on(q, "dock", at(21, 8))
    folder = home / "schedule"
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    assert stat.S_IMODE((folder / "agent.json").stat().st_mode) == 0o600
