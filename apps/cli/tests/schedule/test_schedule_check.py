"""One check of the schedule agent (`dock schedule check`): what it adds, what it runs, and what it leaves alone."""

import os
import signal
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "tests" / "queueretry"))
sys.path.insert(0, str(ROOT / "tests" / "schedule"))

import pytest
from hostkit import launchd
from hostkit.queue import Queue
from hostkit.schedule import Schedules
from hostkit.timing import Timing
from retrykit import add_jobs, call, flow_file, new_store, scripted
from schedulekit import EVERY, START, Clock, Launchctl, Ticks, add, captured, check, jobs, script, switch_on
from src.commands import schedule as schedule_cmd
from src.main import main


@pytest.fixture
def store():
    return new_store()


@pytest.fixture
def clock():
    return Clock()


def test_only_scheduled_jobs_and_their_automatic_retries_run(store, clock, notified):
    add_jobs(store, "one", "two")
    add(store, retries=1)
    switch_on(store)
    clock.now += 300
    runner = scripted(1, 1)
    assert check(store, clock, runner=runner)[0] == 0
    assert [argv[-1] for argv in runner.calls] == ["news", "news"]
    assert jobs(store) == [(None, "queued"), (None, "queued"), (1, "failed"), (1, "failed")]
    assert notified == [
        ("dock queue: job 4 failed", "news"),
        ("dock queue: 1 failed", "scheduled jobs finished"),
    ]
    call(store, ["retry", "4"])  # typed by the user: now a hand-queued job
    assert check(store, clock, runner=runner)[0] == 0
    assert len(runner.calls) == 2 and jobs(store)[-1] == (None, "queued")


def test_with_a_runner_open_the_job_is_only_added_and_a_later_check_runs_it(store, clock):
    add(store)
    switch_on(store)
    clock.now += 300
    runner = scripted()
    with Queue(store.home).lock():
        assert check(store, clock, runner=runner) == (0, "", "")
        assert (jobs(store), runner.calls) == ([(1, "queued")], [])
    check(store, clock, runner=runner)
    assert (jobs(store), len(runner.calls)) == ([(1, "done")], 1)


def test_a_schedule_due_during_a_long_job_is_added_meanwhile_and_runs_after_it(store, clock):
    add(store, "a")
    add(store, "b", timing=Timing("every", seconds=400))
    switch_on(store)
    clock.now += 300
    ticks, seen = Ticks(), []

    def runner(argv, cwd, emit, on_start, **kw):
        seen.append(argv[-1])
        if argv[-1] == "a":
            clock.now += 100
            ticks.step()
            seen.append(jobs(store))
        return 0

    check(store, clock, runner=runner, wait=ticks)
    assert seen == ["a", [(1, "running"), (2, "queued")], "b"]


def test_a_job_that_overruns_its_interval_skips_turns_and_does_not_run_again_at_once(store, clock):
    add(store)
    switch_on(store)
    clock.now += 300
    ticks, lists = Ticks(), []

    def runner(argv, cwd, emit, on_start, **kw):
        for _ in range(2):
            clock.now += 300
            ticks.step()
        lists.append(captured(schedule_cmd.cmd_schedule, store, ["list"], now=clock.now)[1])
        return 0

    check(store, clock, runner=runner, wait=ticks)
    clock.now += 60
    check(store, clock, runner=runner, wait=ticks)
    assert jobs(store) == [(1, "done")]
    assert len(lists) == 1 and lists[0].endswith("skipped\n")
    assert Schedules(store.home).agent().last_check == clock.now


def test_a_turn_due_just_before_the_job_ends_is_skipped_too(store, clock):
    add(store)
    switch_on(store)
    clock.now += 300

    def runner(argv, cwd, emit, on_start, **kw):
        clock.now += 330  # the next turn came after the last tick, while the job was still running
        return 0

    check(store, clock, runner=runner)
    clock.now += 60
    check(store, clock, runner=runner)
    assert jobs(store) == [(1, "done")]


@pytest.mark.parametrize("retries, code, after", [(0, 0, ["done"]), (0, 1, ["failed"]), (1, 1, ["failed", "queued"])])
def test_a_stop_as_a_job_ends_keeps_its_result_retry_and_notification(
    store, clock, monkeypatch, notified, retries, code, after
):
    add(store, retries=retries)
    switch_on(store)
    clock.now += 300
    real = Schedules.enqueue_due

    def stopped(self, q, now):  # the stop arrives in the last look for due schedules, after the child exited
        if any(j.status == "running" for j in q.jobs()):
            os.kill(os.getpid(), signal.SIGTERM)
        return real(self, q, now)

    monkeypatch.setattr(Schedules, "enqueue_due", stopped)
    assert check(store, clock, runner=scripted(code))[0] == 130
    assert [status for _, status in jobs(store)] == after
    assert notified == ([] if retries else [(f"dock queue: job 1 {after[0]}", "news")])


def test_an_error_adding_due_schedules_as_a_job_ends_does_not_change_its_result(store, clock, monkeypatch):
    add(store)
    switch_on(store)
    clock.now += 300
    real = Schedules.enqueue_due

    def broken(self, q, now):
        if any(j.status == "running" for j in q.jobs()):
            raise OSError("disk full")
        return real(self, q, now)

    monkeypatch.setattr(Schedules, "enqueue_due", broken)
    code, _, err = check(store, clock, runner=scripted())
    assert (code, jobs(store)) == (0, [(1, "done")]) and "disk full" in err


def test_a_job_whose_folder_is_gone_names_it(store, clock, tmp_path):
    gone = tmp_path / "go\x1bne"
    Schedules(store.home).add(EVERY, ["news"], str(gone), None, None, now=START)
    switch_on(store)
    clock.now += 300
    check(store, clock, exe=sys.executable)  # the real runner
    [job] = Queue(store.home).jobs()
    assert (job.status, job.exit) == ("failed", 127)
    assert str(tmp_path) in job.error and "\x1b" not in job.error


def test_a_job_runs_the_approved_flow_after_its_file_was_edited(store, clock, monkeypatch):
    monkeypatch.delenv("TOKEN", raising=False)  # the fake dm plugin declares it
    path = Path(flow_file(store))
    args = ["add", "--every", "5m", "--yes", "flow", "run", str(path), "url=http://x"]
    assert captured(schedule_cmd.cmd_schedule, store, args, now=START)[0] == 0
    path.write_text(path.read_text().replace("download", "edited"))
    switch_on(store)
    clock.now += 300
    ran = []

    def runner(argv, cwd, emit, on_start, **kw):
        ran.append(Path(argv[-1]).read_text())
        return 0

    check(store, clock, runner=runner)
    assert jobs(store) == [(1, "done")]
    assert len(ran) == 1 and "download" in ran[0] and "http://x" in ran[0] and "edited" not in ran[0]


def test_once_the_agent_is_off_its_runner_starts_no_job_but_the_users_does(store, clock):
    add(store, "a")
    add(store, "b")
    switch_on(store)
    clock.now += 300
    seen = []

    def runner(argv, cwd, emit, on_start, **kw):
        seen.append(argv[-1])
        Schedules(store.home).switch_off()
        return 0

    assert check(store, clock, runner=runner)[0] == 0
    assert (seen, jobs(store)) == (["a"], [(1, "done"), (2, "queued")])
    assert call(store, ["run"], runner=runner)[0] == 0
    assert (seen, jobs(store)) == (["a", "b"], [(1, "done"), (2, "done")])


def test_an_error_in_one_tick_is_logged_and_the_next_one_works(store, clock, monkeypatch):
    add(store, "a")
    add(store, "b", timing=Timing("every", seconds=400))
    switch_on(store)
    clock.now += 300
    ticks, real, seen = Ticks(), Schedules.enqueue_due, []

    def broken(*_):
        raise OSError("disk full")

    def runner(argv, cwd, emit, on_start, **kw):
        seen.append(argv[-1])
        if argv[-1] == "a":
            clock.now += 100
            monkeypatch.setattr(Schedules, "enqueue_due", broken)
            ticks.step()
            monkeypatch.setattr(Schedules, "enqueue_due", real)
            ticks.step()
        return 0

    _, _, err = check(store, clock, runner=runner, wait=ticks)
    assert seen == ["a", "b"] and "disk full" in err
    assert not ticks.thread.is_alive()


def test_a_stop_signal_cancels_the_job_and_ends_the_ticker(store, clock):
    add(store, "a")
    add(store, "b")
    switch_on(store)
    clock.now += 300
    ticks, blocked = Ticks(), []

    def wait(stop):
        blocked.append(signal.pthread_sigmask(signal.SIG_BLOCK, []))
        return ticks(stop)

    def runner(argv, cwd, emit, on_start, **kw):
        ticks.step()
        os.kill(os.getpid(), signal.SIGTERM)
        time.sleep(1)  # the runner's handler raises before this ends

    assert check(store, clock, runner=runner, wait=wait)[0] == 130
    assert jobs(store) == [(1, "cancelled"), (2, "queued")]
    assert not ticks.thread.is_alive()
    assert {signal.SIGTERM, signal.SIGINT, signal.SIGHUP} <= blocked[0]


def test_a_dead_runners_job_runs_again_only_when_it_was_a_scheduled_one(store, clock):
    q = add_jobs(store, "hand")
    q.update(1, status="running")
    add(store)
    switch_on(store)
    runner = scripted()
    check(store, clock, runner=runner)
    assert (jobs(store), runner.calls) == ([(None, "running")], [])
    clock.now += 300
    Schedules(store.home).enqueue_due(q, clock.now)
    q.update(2, status="running")
    check(store, clock, runner=runner)
    assert [argv[-1] for argv in runner.calls] == ["news"] and jobs(store)[1] == (1, "done")


def test_nothing_happens_while_the_agent_is_off(store, clock):
    assert check(store, clock) == (0, "", "")
    assert list(Path(store.home).iterdir()) == []


def test_a_users_queue_run_is_told_that_scheduled_jobs_are_running(store, clock):
    add(store)
    switch_on(store)
    clock.now += 300
    seen = []

    def runner(argv, cwd, emit, on_start, **kw):
        seen.append(call(store, ["run"]))
        return 0

    check(store, clock, runner=runner)
    text = f"dock: queue: scheduled jobs are running (pid {os.getpid()}); try again when they are done\n"
    assert seen == [(1, "", text)]


@pytest.mark.parametrize("change", ["permission", "removed"])
def test_a_flow_that_changed_since_its_approval_fails_and_says_to_add_the_schedule_again(
    store, clock, monkeypatch, change
):
    monkeypatch.delenv("TOKEN", raising=False)  # the fake dm plugin declares it
    args = ["add", "--every", "5m", "--yes", "flow", "run", flow_file(store), "url=http://x"]
    assert captured(schedule_cmd.cmd_schedule, store, args, now=START)[0] == 0
    switch_on(store)
    if change == "permission":
        store.by_id["dev.dock.dm"].permissions.append("llm")
    else:
        del store.by_id["dev.dock.dm"]
    clock.now += 300
    runner = scripted()
    check(store, clock, runner=runner)
    [job] = Queue(store.home).jobs()
    assert (job.status, runner.calls) == ("failed", [])
    assert job.error.endswith("; add the schedule again") and "add it again" not in job.error


def test_a_job_that_asks_fails_at_once_and_is_notified_once(store, clock, notified, tmp_path):
    add(store)
    switch_on(store)
    clock.now += 300
    exe = script(tmp_path, f"#!{sys.executable}\nprint('name: ' + input())\n")
    check(store, clock, exe=exe)  # the real runner: its child gets no terminal to ask on
    [job] = Queue(store.home).jobs()
    assert job.status == "failed" and "EOFError" in job.error
    assert [t for t, _ in notified if "job 1" in t] == ["dock queue: job 1 failed"]


def test_the_saved_settings_reach_the_jobs_child(store, clock, monkeypatch, tmp_path):
    monkeypatch.setenv("DOCK_LLM_URL", "http://old")
    add(store)
    switch_on(store, DOCK_LLM_URL="http://saved")
    clock.now += 300
    check(store, clock, exe=script(tmp_path, '#!/bin/sh\necho "url $DOCK_LLM_URL"\n'))
    assert Queue(store.home).log_path(1).read_text().startswith("url http://saved\n")


def test_a_saved_time_zone_counts_for_the_due_times(store, monkeypatch):
    monkeypatch.setenv("TZ", "UTC")
    try:
        add(store, timing=Timing("daily", minute=450), now=0.0)  # 1970-01-01 00:00 UTC, 14:00 in Kiritimati
        switch_on(store, now=0.0, TZ="Etc/GMT-14")
        time.tzset()
        check(store, Clock(8 * 3600.0), runner=scripted())  # past 07:30 UTC, not past 07:30 there
        assert jobs(store) == []
        check(store, Clock(18 * 3600.0), runner=scripted())
        assert jobs(store) == [(1, "done")]
    finally:
        monkeypatch.undo()
        time.tzset()


def test_unreadable_saved_settings_run_nothing(store, clock):
    add(store)
    schedules = switch_on(store)
    (schedules.root / "env.json").write_text("{")
    clock.now += 300
    code, _, err = check(store, clock, runner=scripted())
    assert (code, jobs(store)) == (1, []) and "dock schedule on" in err


def test_the_folders_of_a_new_schedule_are_opened_once(store, clock, monkeypatch, tmp_path):
    folders = [str(tmp_path / name) for name in ("cwd", "in", "gone")]
    for f in folders[:2]:
        os.mkdir(f)
    Schedules(store.home).add(Timing("daily", minute=1), ["news"], *folders, now=START)
    switch_on(store)
    opened, real = [], os.listdir

    def listdir(path="."):
        opened.append(path)
        return real(path)

    monkeypatch.setattr(os, "listdir", listdir)
    _, _, err = check(store, clock)
    check(store, clock)
    assert [p for p in opened if p in folders] == folders
    assert folders[2] in err


def test_a_folder_that_never_answers_does_not_stop_the_check(store, clock, monkeypatch):
    add(store)
    switch_on(store)
    clock.now += 300
    release = threading.Event()
    monkeypatch.setattr(os, "listdir", lambda path=".": release.wait(30))
    try:
        _, _, err = check(store, clock, runner=scripted(), look_for=0.05)
    finally:
        release.set()
    assert jobs(store) == [(1, "done")] and "no answer" in err
    assert Schedules(store.home).all()[0].looked


def test_the_folders_of_a_schedule_added_during_a_job_are_opened_before_it_runs(store, clock, monkeypatch, tmp_path):
    add(store, "a")
    switch_on(store)
    clock.now += 300
    ticks, seen, real = Ticks(), [], os.listdir

    def listdir(path="."):
        if path == str(tmp_path):
            seen.append(jobs(store))
        return real(path)

    def runner(argv, cwd, emit, on_start, **kw):
        seen.append(argv[-1])
        if argv[-1] == "a":
            Schedules(store.home).add(EVERY, ["b"], str(tmp_path), None, None, now=START)
            ticks.step()
        return 0

    monkeypatch.setattr(os, "listdir", listdir)
    check(store, clock, runner=runner, wait=ticks)
    assert seen == ["a", [(1, "running")], "b"]


def test_a_folder_that_does_not_answer_during_a_job_does_not_hold_up_the_end(store, clock, monkeypatch, tmp_path):
    add(store, "a")
    switch_on(store)
    clock.now += 300
    ticks, opening, release, gave_up, real = Ticks(), threading.Event(), threading.Event(), [], os.listdir

    def listdir(path="."):
        if path == str(tmp_path):
            opening.set()
            gave_up.append(not release.wait(20))
        return real(path)

    def runner(argv, cwd, emit, on_start, **kw):
        clock.now += 60
        Schedules(store.home).add(EVERY, ["b"], str(tmp_path), None, None, now=clock.now)
        ticks.go.release()
        assert opening.wait(10), "the folder was not opened"
        return 0

    monkeypatch.setattr(os, "listdir", listdir)
    try:
        check(store, clock, runner=runner, wait=ticks)
        ended_first = gave_up == []
    finally:
        release.set()
    assert ended_first and jobs(store) == [(1, "done")]
    schedules = Schedules(store.home)
    assert schedules.agent().last_check == clock.now
    assert not schedules.all()[1].looked  # the next check opens it again


def test_a_check_of_100_schedules_with_none_due_is_quick_and_starts_nothing(store, clock):
    for _ in range(100):
        add(store)
    switch_on(store)
    runner = scripted()
    began = time.monotonic()
    assert check(store, clock, runner=runner)[0] == 0
    assert time.monotonic() - began < 1
    assert (runner.calls, jobs(store)) == ([], [])


def test_main_runs_a_check_without_the_configured_folders(monkeypatch, tmp_path, capsys):
    monkeypatch.chdir(tmp_path)  # restored at the end: the last main() moves into the out folder
    home = tmp_path / "home"
    home.mkdir()
    (home / "config.toml").write_text(f'[paths]\nout = "{tmp_path}/out"\n')
    monkeypatch.setenv("DOCK_HOME", str(home))
    assert main(["schedule", "check"]) == 0
    assert not (tmp_path / "out").exists()
    main(["schedule", "bogus"])
    assert "check" not in capsys.readouterr().err


@pytest.mark.parametrize("sub", ["list", "off"])
def test_a_bad_paths_setting_stops_neither_list_nor_off_but_still_stops_add(monkeypatch, tmp_path, capsys, sub):
    monkeypatch.setattr(launchd, "run_bounded", Launchctl())
    home = tmp_path / "home"
    home.mkdir()
    (home / "config.toml").write_text('[paths]\nout = "relative"\n')
    monkeypatch.setenv("DOCK_HOME", str(home))
    assert main(["schedule", sub]) == 0
    assert "off" in capsys.readouterr().out
    assert main(["schedule", "add", "--daily", "07:30", "news"]) == 1
    assert "[paths]" in capsys.readouterr().err
