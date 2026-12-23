"""The launchd user agent that runs `dock schedule check` every minute: its plist, the settings it saves, its log.

No CLI knowledge beyond that command. Everything it keeps is under <home>/schedule, but for the plist.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import plistlib
import re
import subprocess
import sys
import time
from collections.abc import Callable, Mapping
from pathlib import Path

from hostkit import uimsg
from hostkit.queue import LockHeld, Queue, write_private
from hostkit.schedule import Schedules

AGENTS_DIR = Path.home() / "Library" / "LaunchAgents"
LAUNCHCTL = "/bin/launchctl"
INTERVAL = 60  # seconds between checks
EXIT_TIMEOUT = 30  # seconds launchd gives a stopping agent: the queue runner needs up to 15 to stop its child
STOP_WAIT = 35.0  # seconds to wait for an agent told to stop (bootout returns before it has)
STOP_POLL = 0.5
CALL_TIMEOUT = 15.0  # seconds one launchctl call may take
LOG_MAX = 512 * 1024
LOG_KEEP = 256 * 1024

SAVED_NAMES = ("PATH", "LANG", "TZ")
SAVED_PREFIXES = ("LC_", "DOCK_")
# set by dock for one run, or describing one terminal: never saved
PER_RUN = (
    "DOCK_RUN_NAME",
    "DOCK_PEER_JOB",
    "DOCK_SERVER_PORT",
    "DOCK_PLUGIN_ID",
    "DOCK_API_VERSION",
    "DOCK_PLAIN",
    "DOCK_NO_READLINE",
)
SECRET_WORDS = ("TOKEN", "KEY", "SECRET", "PASSWORD")
_URL_WITH_USER = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://[^/?#\s]*@")


def split_env(environ: Mapping[str, str]) -> tuple[dict[str, str], list[str]]:
    """(the variables to save for scheduled runs, the DOCK_* names left out as secrets)."""
    saved: dict[str, str] = {}
    left_out = []
    for name, value in environ.items():
        if name in PER_RUN or not (name in SAVED_NAMES or name.startswith(SAVED_PREFIXES)):
            continue
        if any(word in name.upper() for word in SECRET_WORDS) or _URL_WITH_USER.search(value):
            if name.startswith("DOCK_"):
                left_out.append(name)
            continue
        saved[name] = value
    return saved, sorted(left_out)


class AgentError(Exception):
    """The agent could not be switched on or off, or its settings not read; the message is fit to show."""


def run_bounded(argv: list[str], timeout: float) -> tuple[int, str]:
    """(exit code, output); OSError when it cannot be run or takes longer than `timeout` (it is then killed)."""
    try:
        done = subprocess.run(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise TimeoutError(f"no answer in {timeout:g} s") from None
    return done.returncode, done.stdout


class Agent:
    """The agent of one dock home. `run`, `agents_dir`, `platform`, `uid`, `sleep` and `clock` replace launchctl, the
    LaunchAgents folder and the system (tests)."""

    def __init__(
        self,
        home: Path,
        *,
        run: Callable[[list[str], float], tuple[int, str]] | None = None,
        agents_dir: Path | None = None,
        platform: str = sys.platform,
        uid: int | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.home = Path(os.path.abspath(home))
        self.root = self.home / "schedule"
        self.log = self.root / "agent.log"
        self.env = self.root / "env.json"
        self.label = f"dev.dock.schedule.{hashlib.sha256(os.path.realpath(home).encode()).hexdigest()[:8]}"
        self.plist = (agents_dir or AGENTS_DIR) / f"{self.label}.plist"
        self.platform = platform
        self.domain = f"gui/{os.getuid() if uid is None else uid}"
        self._run = run or run_bounded
        self._sleep = sleep
        self._clock = clock

    def supported(self) -> bool:
        return self.platform == "darwin"

    def _ctl(self, *args: str) -> tuple[int, str]:
        """(exit code, output fit to show) of one launchctl call."""
        try:
            code, out = self._run([LAUNCHCTL, *args], CALL_TIMEOUT)
        except OSError as e:
            raise AgentError(f"launchctl {args[0]}: {e.strerror or e}") from e
        return code, uimsg.sanitize(" ".join(out.split()))[:300]

    def loaded(self) -> bool:
        return self._ctl("print", f"{self.domain}/{self.label}")[0] == 0

    def wait_while(self, busy: Callable[[], bool]) -> bool:
        """Wait until `busy()` is false; False when it still is after STOP_WAIT seconds."""
        end = self._clock() + STOP_WAIT
        while busy():
            if self._clock() >= end:
                return False
            self._sleep(STOP_POLL)
        return True

    def _unload(self) -> None:
        """Stop the agent and wait until launchd no longer knows it."""
        _, said = self._ctl("bootout", f"{self.domain}/{self.label}")  # its code says little: print decides
        if not self.wait_while(self.loaded):
            detail = f" ({said})" if said else ""
            raise AgentError(f"the agent did not stop within {STOP_WAIT:.0f} s{detail}; try again")

    def _plist(self, exe: str, env: Mapping[str, str]) -> bytes:
        return plistlib.dumps(
            {
                "Label": self.label,
                "ProgramArguments": [exe, "schedule", "check"],
                "StartInterval": INTERVAL,
                "RunAtLoad": True,
                "WorkingDirectory": str(self.home),
                "ExitTimeOut": EXIT_TIMEOUT,
                "StandardOutPath": "/dev/null",
                "StandardErrorPath": str(self.log),
                # nothing else: the saved settings stay in env.json, which only the user can read
                "EnvironmentVariables": {"DOCK_HOME": str(self.home), "PATH": env.get("PATH", os.defpath)},
            }
        )

    def _save(self, env: Mapping[str, str]) -> None:
        """env.json, and the log as 0600 before launchd would create it readable by all."""
        self.home.mkdir(parents=True, exist_ok=True)
        self.root.mkdir(mode=0o700, exist_ok=True)
        fd = os.open(self.log, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
        try:
            os.fchmod(fd, 0o600)
        finally:
            os.close(fd)
        # DOCK_HOME as it is in the plist: the shell's may be relative to another folder
        write_private(self.env, json.dumps({**env, "DOCK_HOME": str(self.home)}))

    def on(self, exe: str, env: Mapping[str, str]) -> None:
        """Save the settings and leave one loaded agent running `exe`. AgentError when there is no launchd (nothing is
        written), when a job of the running agent would be killed by a reload (nothing is changed), or when launchd
        does not take the agent (it is then off)."""
        if not self.supported():
            raise AgentError("schedules need macOS (launchd)")
        plist = self._plist(exe, env)
        loaded = self.loaded()
        try:
            current = self.plist.read_bytes()
        except OSError:
            current = None
        q, schedules = Queue(self.home), Schedules(self.home)
        if loaded and current == plist:
            self._save(env)
            schedules.switch_on(q, exe, time.time())
            return
        if loaded:
            try:
                with q.lock():  # held until the old agent is gone, so it cannot start a job that would be killed
                    self._unload()
            except LockHeld as e:
                if e.scheduled:
                    raise AgentError("scheduled jobs are running; try again when they are done") from None
                self._unload()  # the user's own runner has the queue: the agent runs no job
        try:
            self._save(env)
            schedules.switch_on(q, exe, time.time())
            self.plist.parent.mkdir(parents=True, exist_ok=True)
            write_private(self.plist, plist.decode())
            code, said = self._ctl("bootstrap", self.domain, str(self.plist))
            if code != 0 or not self.loaded():
                raise AgentError(f"launchd did not start the agent: {said or f'exit {code}'}")
        except OSError, AgentError:
            with contextlib.suppress(OSError, AgentError):  # the first error is the one to show
                self.off()
            raise

    def off(self) -> None:
        """Stop and remove the agent; the schedules stay. A job it is running is cancelled by its runner. First no
        check may add jobs any more, then the agent is stopped."""
        Schedules(self.home).switch_off()
        if not self.supported():
            return
        if self.loaded():
            self._unload()
        self.plist.unlink(missing_ok=True)
        self.env.unlink(missing_ok=True)

    def saved_env(self) -> dict[str, str]:
        """The settings `on` saved."""
        try:
            env = json.loads(self.env.read_text(encoding="utf-8"))
        except OSError, ValueError:
            env = None
        if not isinstance(env, dict) or not all(isinstance(v, str) for v in env.values()):
            raise AgentError("the saved settings cannot be read; run dock schedule on again")
        return env

    def trim_log(self) -> None:
        """Keep the newest LOG_KEEP bytes of a log past LOG_MAX, in the same file: launchd holds it open to append."""
        with contextlib.suppress(FileNotFoundError), open(self.log, "r+b") as f:
            size = f.seek(0, os.SEEK_END)
            if size <= LOG_MAX:
                return
            f.seek(size - LOG_KEEP)
            newest = f.read()
            newest = newest[newest.find(b"\n") + 1 :]  # from a whole line on
            f.seek(0)
            f.write(newest)
            f.truncate()
