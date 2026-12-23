"""The launchd agent: what it saves, its plist, switching it on and off (with a fake launchctl), and its log."""

import json
import os
import plistlib
import stat

import pytest

from hostkit import launchd
from hostkit.launchd import split_env
from hostkit.queue import LockHeld, Queue
from hostkit.schedule import Schedules
from hostkit.timing import Timing

ENV = {"PATH": "/opt/bin:/bin", "DOCK_LLM_URL": "http://h:1"}


@pytest.fixture
def home(tmp_path):
    return tmp_path / "home"


class Time:
    """A clock that only its own sleep moves."""

    def __init__(self):
        self.now = 0.0

    def clock(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


@pytest.fixture
def agent(home, launchctl):
    t = Time()
    return launchd.Agent(home, run=launchctl, platform="darwin", uid=501, sleep=t.sleep, clock=t.clock)


def plists():
    return sorted(launchd.AGENTS_DIR.iterdir()) if launchd.AGENTS_DIR.is_dir() else []


def mode(path):
    return stat.S_IMODE(os.stat(path).st_mode)


def test_only_settings_without_secrets_are_saved_and_left_out_dock_names_are_listed():
    kept = {"PATH": "/bin", "LANG": "C", "LC_ALL": "C", "TZ": "UTC", "DOCK_HOME": "/h", "DOCK_LLM_URL": "http://h:1"}
    secret = {
        "DOCK_X_TOKEN": "t",
        "DOCK_API_KEY": "k",
        "DOCK_Secret": "s",
        "DOCK_PASSWORD_FILE": "p",
        "DOCK_PROXY": "http://me:pw@host:3128/x",
    }
    ignored = {"DOCK_RUN_NAME": "r", "DOCK_PEER_JOB": "1", "DOCK_PLAIN": "1", "DOCK_SERVER_PORT": "1", "HOME": "/u", "HF_TOKEN": "h"}
    saved, left_out = split_env(kept | secret | ignored)
    assert saved == kept
    assert left_out == sorted(secret)


def test_on_twice_leaves_one_agent_and_refreshes_only_the_saved_settings(home, agent, launchctl):
    agent.on("/bin/dock", ENV)
    agent.on("/bin/dock", ENV | {"DOCK_LLM_URL": "http://h:2", "DOCK_HOME": "relative"})
    assert launchctl.loaded and launchctl.calls.count("bootstrap") == 1 and "bootout" not in launchctl.calls
    assert agent.saved_env() == {"PATH": ENV["PATH"], "DOCK_LLM_URL": "http://h:2", "DOCK_HOME": str(home)}
    assert Schedules(home).agent().on
    [path] = plists()
    data = plistlib.loads(path.read_bytes())
    log = home / "schedule" / "agent.log"
    assert data == {
        "Label": path.stem,
        "ProgramArguments": ["/bin/dock", "schedule", "check"],
        "StartInterval": 60,
        "RunAtLoad": True,
        "WorkingDirectory": str(home),
        "ExitTimeOut": 30,
        "StandardOutPath": "/dev/null",
        "StandardErrorPath": str(log),
        "EnvironmentVariables": {"DOCK_HOME": str(home), "PATH": ENV["PATH"]},
    }
    assert (mode(log.parent), mode(log), mode(log.parent / "env.json")) == (0o700, 0o600, 0o600)


def test_a_changed_dock_path_reloads_the_agent_once_the_old_one_is_gone(home, agent, launchctl):
    agent.on("/old/dock", ENV)
    launchctl.lingers = 5  # the fake refuses a bootstrap before that
    agent.on("/new/dock", ENV)
    assert launchctl.loaded and launchctl.calls.count("bootstrap") == 2
    assert Schedules(home).agent().exe == "/new/dock"


def test_a_reload_is_refused_while_the_agent_runs_a_job(home, agent, launchctl):
    agent.on("/old/dock", ENV)
    before = {p: p.read_bytes() for p in [*plists(), home / "schedule" / "env.json", home / "schedule" / "agent.json"]}
    with Queue(home).lock(scheduled=True):
        with pytest.raises(launchd.AgentError, match="try again"):
            agent.on("/new/dock", {"PATH": "/x"})
        agent.on("/old/dock", ENV)  # nothing to reload: fine
    assert "bootout" not in launchctl.calls
    assert {p: p.read_bytes() for p in before} == before
    with Queue(home).lock():  # the user's own runner is no reason to refuse
        agent.on("/new/dock", ENV)


def test_no_runner_can_start_while_the_old_agent_is_stopped_for_a_reload(home, agent, launchctl):
    agent.on("/old/dock", ENV)
    held = []

    def bootout():
        try:
            with Queue(home).lock():
                held.append(False)
        except LockHeld:
            held.append(True)

    launchctl.on_bootout = bootout
    agent.on("/new/dock", ENV)
    assert held == [True]


def test_off_first_stops_new_jobs_then_waits_and_removes_the_agent(home, agent, launchctl):
    Schedules(home).add(Timing("every", seconds=300), ["news"], "/", None, None, now=0)
    agent.on("/bin/dock", ENV)
    launchctl.lingers = 5
    seen = []
    launchctl.on_bootout = lambda: seen.append(Schedules(home).agent().on)
    agent.off()
    assert (seen, launchctl.loaded, plists()) == ([False], False, [])
    assert not (home / "schedule" / "env.json").exists()
    assert len(Schedules(home).all()) == 1


def test_off_gives_up_on_an_agent_that_never_stops(home, agent, launchctl):
    agent.on("/bin/dock", ENV)
    launchctl.lingers = 10**6
    with pytest.raises(launchd.AgentError, match="35"):
        agent.off()
    assert not Schedules(home).agent().on


def test_without_launchd_on_is_refused_and_writes_nothing(home, launchctl):
    with pytest.raises(launchd.AgentError, match="macOS"):
        launchd.Agent(home, run=launchctl, platform="linux").on("/bin/dock", ENV)
    assert (home.exists(), plists(), launchctl.calls) == (False, [], [])


def test_a_failed_bootstrap_leaves_the_agent_off_and_says_why(home, agent, launchctl):
    launchctl.refuses = "Bootstrap failed: 5:\n Input/output \x1b[2Jerror"
    with pytest.raises(launchd.AgentError) as e:
        agent.on("/bin/dock", ENV)
    assert "Bootstrap failed: 5: Input/output" in str(e.value) and "\x1b" not in str(e.value)
    assert not Schedules(home).agent().on
    assert plists() == [] and not (home / "schedule" / "env.json").exists()


@pytest.mark.parametrize("text", ["{", "[]", json.dumps({"PATH": 1})])
def test_damaged_saved_settings_are_an_error(home, agent, text):
    agent.on("/bin/dock", ENV)
    (home / "schedule" / "env.json").write_text(text)
    with pytest.raises(launchd.AgentError, match="dock schedule on"):
        agent.saved_env()


def test_a_long_log_keeps_its_newest_part_in_the_same_file(home, agent):
    agent.on("/bin/dock", ENV)
    log = home / "schedule" / "agent.log"
    with open(log, "ab", buffering=0) as held:  # as launchd holds it
        held.write(b"short\n")
        agent.trim_log()
        assert log.read_bytes() == b"short\n"
        for n in range(60_000):
            held.write(b"line %06d\n" % n)
        agent.trim_log()
        held.write(b"after\n")
    text = log.read_bytes()
    assert 200 * 1024 < len(text) <= 256 * 1024 + 6
    assert text.startswith(b"line ") and text.endswith(b"line 059999\nafter\n")
