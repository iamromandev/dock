"""`dock schedule on` and `off`, with a fake launchctl."""

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "tests" / "queueretry"))
sys.path.insert(0, str(ROOT / "tests" / "schedule"))

import pytest
from hostkit.launchd import Agent
from hostkit.queue import Queue
from hostkit.schedule import Schedules
from retrykit import new_store
from schedulekit import Launchctl, add, captured, jobs
from src.commands.schedule import cmd_schedule


@pytest.fixture
def store():
    return new_store()


@pytest.fixture
def launchctl():
    return Launchctl()


def call(store, launchctl, *args, platform="darwin", sleep=lambda _: None):
    agent = Agent(store.home, run=launchctl, platform=platform, sleep=sleep)
    return captured(cmd_schedule, store, list(args), agent=agent)


def test_on_names_what_it_saved_and_left_out_but_shows_no_value(store, launchctl, monkeypatch):
    for name in [n for n in os.environ if n.startswith("DOCK_")]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("DOCK_LLM_URL", "http://llm-host:1")
    monkeypatch.setenv("DOCK_X_TOKEN", "hunter2")
    monkeypatch.setenv("DOCK_PROXY", "http://me:hunter3@proxy-host")
    code, out, err = call(store, launchctl, "on")
    assert (code, launchctl.loaded) == (0, True)
    saved, left_out = out.splitlines()[1:]
    assert "DOCK_LLM_URL" in saved and "PATH" in saved and "DOCK_X" not in saved
    assert "DOCK_PROXY, DOCK_X_TOKEN" in left_out and "DOCK_LLM_URL" not in left_out
    assert not any(v in out + err for v in ("llm-host", "hunter", "proxy-host", os.environ["PATH"]))


def test_off_stops_the_agent_and_list_still_shows_the_schedules(store, launchctl):
    add(store)
    call(store, launchctl, "on")
    assert call(store, launchctl, "off") == (0, "the agent is off\n", "")
    assert not launchctl.loaded
    out = captured(cmd_schedule, store, ["list"])[1]
    assert out.startswith("agent: off\n 1  every 5m")


@pytest.mark.parametrize("scheduled", [True, False])
def test_off_names_the_job_it_cancelled_but_leaves_one_of_the_users_own_runner(store, launchctl, scheduled):
    call(store, launchctl, "on")
    q = Queue(store.home)
    for turn in (1, 2):
        q.add(["news"], "/", None, None, schedule=1, turn=turn)
    q.claim_next()
    q.update(1, status="cancelled")  # an earlier one: not this off's doing
    q.claim_next()
    lock = q.lock(scheduled)
    lock.__enter__()

    def stop():  # what the agent's runner does on SIGTERM
        q.update(2, status="cancelled")
        lock.__exit__(None, None, None)

    if scheduled:
        launchctl.on_bootout = stop
    code, out, _ = call(store, launchctl, "off")
    said = "job 2 was running and is now cancelled: news\n" if scheduled else ""
    assert (code, out) == (0, f"the agent is off\n{said}")
    assert jobs(store)[1] == (1, "cancelled" if scheduled else "running")
    if not scheduled:
        lock.__exit__(None, None, None)


def test_off_waits_for_the_runner_and_then_names_the_job_it_cancelled(store, launchctl):
    call(store, launchctl, "on")
    q = Queue(store.home)
    q.add(["news"], "/", None, None, schedule=1, turn=1)
    q.claim_next()
    lock = q.lock(scheduled=True)
    lock.__enter__()
    waits = []

    def sleep(seconds):  # the runner needs a while to stop its child
        waits.append(seconds)
        if len(waits) == 3:
            q.update(1, status="cancelled")
            lock.__exit__(None, None, None)

    out = call(store, launchctl, "off", sleep=sleep)
    assert out == (0, "the agent is off\njob 1 was running and is now cancelled: news\n", "")


def test_off_names_a_job_that_started_only_as_the_agent_was_stopped(store, launchctl):
    call(store, launchctl, "on")
    q = Queue(store.home)
    q.add(["news"], "/", None, None, schedule=1, turn=1)

    def stop():  # no runner had the queue when off looked
        q.claim_next(scheduled=True)
        q.update(1, status="cancelled")

    launchctl.on_bootout = stop
    assert "job 1 was running and is now cancelled: news\n" in call(store, launchctl, "off")[1]


def test_off_names_the_scheduled_jobs_still_queued(store, launchctl):
    call(store, launchctl, "on")
    q = Queue(store.home)
    q.add(["hand"], "/", None, None)
    q.add(["news"], "/", None, None, schedule=1, turn=1)
    code, out, _ = call(store, launchctl, "off")
    said = "job 2 stays queued; dock queue run or the next dock schedule on runs it: news\n"
    assert (code, out) == (0, f"the agent is off\n{said}")


def test_without_launchd_on_says_so_and_writes_nothing(store, launchctl):
    code, out, err = call(store, launchctl, "on", platform="linux")
    assert (code, out) == (1, "") and "need macOS" in err
    assert list(Path(store.home).iterdir()) == []


def test_a_failed_start_is_shown_and_leaves_the_agent_off(store, launchctl):
    launchctl.refuses = "Bootstrap failed: \x1b[2J5"
    code, out, err = call(store, launchctl, "on")
    assert (code, out) == (1, "") and "Bootstrap failed: " in err and "\x1b" not in err
    assert not Schedules(store.home).agent().on
