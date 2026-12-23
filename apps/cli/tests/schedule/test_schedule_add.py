"""`dock schedule add`: the checks of `queue add`, the saved schedule, and what it refuses."""

import contextlib
import io
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "tests" / "queueretry"))

import pytest
from flowkit import manifest
from hostkit.queue import Queue
from hostkit.schedule import Schedules
from retrykit import call as queue_call
from retrykit import flow_file, new_store
from src.commands.schedule import cmd_schedule
from src.config import paths
from src.main import main


def at(day, hour, minute=0):
    return datetime(2026, 12, day, hour, minute).timestamp()  # local time, as the command reads it


NIGHT = at(22, 23)  # a Tuesday, 23:00


def call(store, args, now=NIGHT, **kw):
    out, err = io.StringIO(), io.StringIO()
    kw.setdefault("interactive", False)
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cmd_schedule(store, args, now=now, **kw)
    return code, out.getvalue(), err.getvalue()


@pytest.fixture
def store(monkeypatch):
    monkeypatch.delenv("TOKEN", raising=False)  # the fake dm plugin declares it
    return new_store()


def saved(store):
    return Schedules(store.home).all()


@pytest.mark.parametrize(
    "timing, due",
    [
        (["--at", "02:00"], "Wed 23 Dec 02:00"),
        (["--weekly", "mon,fri", "07:30"], "Fri 25 Dec 07:30"),
        (["--every", "6h"], "Wed 23 Dec 05:00"),
    ],
)
def test_add_prints_the_id_next_run_and_that_the_agent_is_off(store, timing, due):
    code, out, _ = call(store, ["add", *timing, "dm", "url=http://x"])
    assert (code, out) == (
        0,
        f"scheduled 1: dm url=http://x\nnext run: {due}\nthe agent is off: run dock schedule on\n",
    )


def test_no_agent_line_when_the_agent_is_on(store):
    Schedules(store.home).switch_on(Queue(store.home), "dock", NIGHT)
    assert "agent" not in call(store, ["add", "--daily", "07:30", "free"])[1]


@pytest.mark.parametrize(
    "args",
    [
        ["dm", "url=http://x"],
        ["--daily", "07:30"],
        ["--at", "25:00", "dm", "url=http://x"],
        ["--daily", "07:30", "--at", "02:00", "dm", "url=http://x"],
        ["--daily", "07:30", "--retries", "1", "--at", "02:00", "dm", "url=http://x"],
        ["--daily", "07:30", "--yes", "--every", "6h", "flow", "run", "f"],
    ],
)
def test_bad_or_double_timings_are_usage_errors_and_save_nothing(store, args):
    code, _, err = call(store, ["add", *args])
    assert code == 2 and "schedule" in err
    assert saved(store) == []


def test_a_command_is_refused_as_queue_add_refuses_it(store):
    for command in (["plugin", "list"], ["schedule", "list"], ["nope"], ["dm"]):
        queued = queue_call(store, ["add", *command])
        code, _, err = call(store, ["add", "--daily", "07:30", *command])
        assert code == queued[0] != 0
        assert err == queued[2].replace("queue:", "schedule:").replace("queued", "scheduled")
    assert saved(store) == []


def test_a_command_keeps_the_folder_the_given_flags_and_retries(store):
    store.dirs = paths.Dirs(Path("/cfg-in"), Path("/out"), "[paths] in", "--out", Path("/start"))
    call(store, ["add", "--daily", "07:30", "--retries", "2", "dm", "url=http://x"])
    [s] = saved(store)
    assert (s.args, s.cwd, s.in_dir, s.out_dir, s.retries, s.kind) == (
        ["dm", "url=http://x"],
        "/start",
        None,
        "/out",
        2,
        "command",
    )


def test_a_flow_is_approved_now_and_its_own_copy_is_kept(store):
    store.dirs = paths.Dirs(Path("/cfg-in"), Path("/out"), "[paths] in", "current folder", Path(store.home))
    path = flow_file(store)
    asked = []

    def yes(question):
        asked.append(question)
        return "y"

    code, out, _ = call(
        store, ["add", "--daily", "07:30", "flow", "run", path, "url=http://x"], interactive=True, ask=yes
    )
    assert (code, asked) == (0, ["Schedule this flow? [y/N] "])
    assert out.startswith(f"scheduled 1: flow run {path} url=http://x\n")
    Path(path).write_text("edited")
    [s] = saved(store)
    copy = Schedules(store.home).snapshot_path(s.id).read_text()
    assert "http://x" in copy and "edited" not in copy
    assert (s.args, s.in_dir, s.out_dir, s.kind) == (["flow", "run"], "/cfg-in", "/out", "flow")
    assert s.grants


@pytest.mark.parametrize("interactive, answer", [(True, "n"), (False, None)])
def test_a_flow_not_approved_saves_nothing(store, interactive, answer):
    code, _, err = call(
        store,
        ["add", "--daily", "07:30", "flow", "run", flow_file(store), "url=http://x"],
        interactive=interactive,
        ask=lambda _: answer,
    )
    assert code == 1
    assert ("not scheduled" if interactive else "--yes") in err
    assert saved(store) == []


@pytest.mark.parametrize("command", [["dm", "url=http://x"], ["flow", "run"]])
def test_a_set_variable_that_would_not_be_saved_is_refused_by_name_before_asking(store, monkeypatch, command):
    monkeypatch.setenv("TOKEN", "hunter2")
    if command == ["flow", "run"]:
        command += [flow_file(store), "url=http://x"]
    asked = []
    code, out, err = call(store, ["add", "--daily", "07:30", *command], interactive=True, ask=asked.append)
    assert (code, out, asked) == (1, "", [])
    assert "TOKEN" in err and "hunter2" not in err
    assert saved(store) == []


def test_the_llm_plugins_variables_count_for_a_plugin_that_may_call_it(store, monkeypatch):
    store.by_id["dev.dock.dm"].permissions.append("llm")
    store.by_id["dev.dock.llm"] = manifest("dev.dock.llm", [], env=["LLM_API_KEY"])
    monkeypatch.setenv("LLM_API_KEY", "hunter2")
    code, _, err = call(store, ["add", "--daily", "07:30", "dm", "url=http://x"])
    assert (code, "LLM_API_KEY" in err) == (1, True)


def test_main_dispatches_schedule(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("DOCK_HOME", str(tmp_path / "home"))
    assert main(["schedule", "bogus"]) == 2
    assert "usage: dock schedule" in capsys.readouterr().err
