"""`dock status`, `dock doctor`, `dock shell` and `dock help` on schedules."""

import os
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
for folder in ("", "queueretry", "schedule", "status", "doctor"):
    sys.path.insert(0, str(ROOT / "tests" / folder))

import pytest
from doctorkit import cmd, report
from doctorkit import new_store as doctor_store
from hostkit.launchd import Agent
from hostkit.queue import Queue
from hostkit.schedule import Schedules
from hostkit.timing import Timing
from retrykit import flow_file
from retrykit import new_store as queue_store
from schedulekit import Launchctl, add, captured, switch_on
from src import main
from src.commands import doctor
from src.commands.schedule import cmd_schedule
from src.commands.shell import Shell
from statuskit import new_store, section, snap, tree

NOW = datetime(2026, 12, 22, 23, 0).timestamp()  # local time, as the commands read it
MORNING = Timing("daily", minute=450)


def status_lines(store, **kw):
    kw.setdefault("clock", lambda: NOW)
    kw.setdefault("platform", "darwin")  # elsewhere the header adds that schedules need macOS
    return section(snap(store, **kw), "schedule")


def test_status_on_an_empty_home_says_none_and_creates_nothing():
    store = new_store()
    before = tree(store.home)
    lines = snap(store)
    assert section(lines, "schedule") == ["schedule: none"]
    assert [line.split(":")[0] for line in lines if line[0] != " "][3:5] == ["queue", "schedule"]
    assert tree(store.home) == before


@pytest.mark.parametrize("on", [True, False])
def test_status_shows_the_next_runs_of_schedule_list_soonest_first(on):
    store = new_store()
    created = NOW - 86400
    if on:
        switch_on(store, created)
    add(store, "later", timing=Timing("daily", minute=600), now=created)  # 10:00, overdue since this morning
    add(store, "gone", timing=Timing("at", minute=0), now=created)  # an --at whose time has passed
    add(store, "sooner\x1b[2J", timing=Timing("every", seconds=7 * 3600), now=NOW - 3600)
    header, *rows = status_lines(store)
    assert header == f"schedule: agent {'on' if on else 'off'}"
    listed = captured(cmd_schedule, store, ["list"], now=NOW)[1].splitlines()[1:]
    due = {line.split()[0]: line.split("  next ")[1][:16].strip() for line in listed}
    for row in rows:
        id = row.split("schedule ")[1].split()[0]
        assert row.startswith("  missed" if due[id] == "-" else f"  {due[id]}")
    order = [row.split("schedule ")[1].split()[0] for row in rows]
    # on: the passed --at and the overdue one are about to run; off: they never will, so the next times count
    assert order == (["2", "1", "3"] if on else ["3", "1", "2"])
    assert "\x1b" not in "".join(rows)


def test_status_reports_damaged_files_on_a_line_and_changes_nothing():
    store = new_store()
    switch_on(store, NOW)
    add(store, now=NOW)
    root = Schedules(store.home).root
    (root / "7.json").write_text("{")
    (root / "agent.json").write_text("{")
    before = tree(store.home)
    header, *rows = status_lines(store, platform="linux")
    assert header == (
        "schedule: agent off, agent.json cannot be read, 1 unreadable schedule file, schedules need macOS"
    )
    assert len(rows) == 1
    assert tree(store.home) == before


def checked_home(*, on=True, loaded=True, exe=None, last=NOW - 30, saved_at=NOW - 3600):
    """A home with one schedule and an agent that is as healthy as the arguments say: (store, launchctl)."""
    store = doctor_store()
    launchctl = Launchctl()
    launchctl.loaded = loaded
    add(store, now=NOW)
    schedules = switch_on(store, NOW - 3600)
    schedules.switch_on(Queue(store.home), exe or sys.executable, NOW - 3600)
    if last is not None:
        schedules.checked(last)
    os.utime(schedules.root / "env.json", (saved_at, saved_at))  # written by every `schedule on`
    if not on:
        schedules.switch_off()
    return store, launchctl


def schedule_checks(store, launchctl, platform="darwin", **over):
    checks = report(
        store,
        launch_agent=lambda home: Agent(home, run=launchctl, platform=platform),
        now=lambda: datetime.fromtimestamp(NOW, UTC),
        **over,
    )
    return [c for c in checks if c.group == "schedule"]


def test_doctor_with_no_schedule_and_no_agent_has_no_schedule_group():
    store = doctor_store()
    assert schedule_checks(store, Launchctl()) == []
    assert not (Path(store.home) / "schedule").exists()


@pytest.mark.parametrize("on", [True, False])
def test_an_agent_without_schedules_still_shows_in_status_and_doctor(on):
    store = doctor_store()
    launchctl = Launchctl()
    if on:
        switch_on(store, NOW)
        launchctl.loaded = True
    else:  # only its plist was left behind
        plist = Agent(store.home).plist
        plist.parent.mkdir(parents=True, exist_ok=True)
        plist.write_text("")
    assert status_lines(store) == [f"schedule: agent {'on' if on else 'off'}"]
    assert schedule_checks(store, launchctl)


@pytest.mark.parametrize(
    "broken, level, subject, said",
    [
        ({"on": False, "loaded": False}, "warn", "agent", "off"),
        ({"loaded": False}, "warn", "agent", "not loaded"),
        ({"exe": "/no/such/dock"}, "fail", "dock path", "/no/such/dock"),
        ({"last": NOW - 2400}, "fail", "last check", "40 min ago"),
        ({"last": None}, "fail", "last check", "never"),
    ],
)
def test_doctor_reports_each_agent_problem_with_a_fix_and_changes_nothing(broken, level, subject, said):
    store, launchctl = checked_home(**broken)
    before = tree(store.home)
    (found,) = schedule_checks(store, launchctl)
    assert (found.level, found.subject) == (level, subject)
    assert said in found.detail and found.fix
    assert tree(store.home) == before
    assert launchctl.loaded == broken.get("loaded", True)


@pytest.mark.parametrize(
    "state, running",
    [
        ({}, False),
        ({"last": NOW - 2400, "saved_at": NOW - 20}, False),  # just switched on again, not checked yet
        ({"last": None, "saved_at": NOW - 20}, False),
        ({"last": NOW - 2400}, True),
    ],
)
def test_doctor_has_no_false_alarm_right_after_on_or_during_a_scheduled_job(state, running):
    store, launchctl = checked_home(**state)
    with Queue(store.home).lock(scheduled=running):
        (found,) = schedule_checks(store, launchctl)
    assert (found.level, found.subject) == ("ok", "agent")


@pytest.mark.parametrize(
    "platform, damaged, said",
    [
        ("linux", None, "need macOS"),
        ("darwin", "agent.json", "agent.json cannot be read"),
        ("darwin", "7.json", "file cannot be read"),
    ],
)
def test_doctor_says_what_is_wrong_without_launchd_or_with_a_damaged_file(platform, damaged, said):
    store, launchctl = checked_home()
    if damaged:
        (Schedules(store.home).root / damaged).write_text("{")
    checks = schedule_checks(store, launchctl, platform)
    (found,) = [c for c in checks if said in c.detail]
    assert found.level == "warn" and found.fix
    assert not any("error:" in c.detail for c in checks)


def test_doctor_warns_when_launchd_does_not_answer_in_time(monkeypatch):
    monkeypatch.setattr(doctor, "LAUNCHD_SECONDS", 0.05)
    monkeypatch.setattr(doctor, "SLACK", 0.05)
    store, _ = checked_home()

    def slow(argv, timeout):
        time.sleep(0.5)
        return 0, ""

    (found,) = schedule_checks(store, slow)
    assert (found.level, found.subject, found.detail) == ("warn", "agent", "launchd not checked in time")


def test_doctor_prints_the_schedule_group_after_the_planner():
    store, launchctl = checked_home(on=False)
    code, out, _ = cmd(store, launch_agent=lambda home: Agent(home, run=launchctl, platform="darwin"))
    heads = [line for line in out.splitlines()[:-1] if not line.startswith(" ")]
    assert (code, heads) == (0, ["core", "plugins", "planner", "schedule", "mesh"])


def shell_line(sh, line):
    return captured(sh.run_line, line)


@pytest.fixture
def shell(monkeypatch):
    monkeypatch.delenv("TOKEN", raising=False)  # the fake dm plugin declares it
    store = queue_store()
    asked = []

    def ask(question):
        asked.append(question)
        return "y"

    sh = Shell(store, SimpleNamespace(), interactive=True, ask=ask)
    sh.asked = asked
    return sh


def test_slash_schedule_is_dock_schedule_and_asks_before_adding_a_flow(shell):
    path = flow_file(shell.store)
    out = shell_line(shell, f"/schedule add --daily 07:30 flow run {path} url=http://x")[1]
    assert shell.asked == ["Schedule this flow? [y/N] "] and "scheduled 1: flow run" in out
    listed = shell_line(shell, "/schedule list")[1]
    assert listed == captured(cmd_schedule, shell.store, ["list"])[1] and "daily 07:30" in listed
    assert "/schedule" in shell.candidates("/sch", "/sch")


def test_slash_schedule_check_does_nothing_but_print_the_usage(shell, monkeypatch):
    switch_on(shell.store, 0, DOCK_LEAKED="1")  # a real check would add and run the due job
    add(shell.store, now=0)
    monkeypatch.delenv("DOCK_LEAKED", raising=False)
    before = tree(shell.store.home)
    _, out, err = shell_line(shell, "/schedule check")
    assert out == "" and err.startswith("usage: dock schedule add") and "check" not in err
    assert tree(shell.store.home) == before and "DOCK_LEAKED" not in os.environ


@pytest.mark.parametrize("text, lead", [(main.BUILTIN_HELP, "  schedule"), (main.SHELL_HELP, "  /schedule")])
def test_help_lists_every_schedule_subcommand_but_not_the_agents_check(text, lead):
    for sub in ("add", "list", "rm", "on|off"):
        assert f"{lead} {sub}" in text
    assert "schedule check" not in text
