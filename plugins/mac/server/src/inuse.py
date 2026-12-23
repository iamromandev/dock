"""What running programs use: the files they have open, and which apps run. When this cannot be found out, everything
counts as in use, so that nothing is removed on a guess."""

import os
import plistlib
import re
import subprocess
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

LSOF = "/usr/sbin/lsof"
PS = "/bin/ps"
MOUNT = "/sbin/mount"
TIMEOUT = 15  # seconds for each program; lsof usually takes 0.3
CANNOT = "cannot check what is in use"
MOUNTED = "another disk is mounted inside it"
NAMED = 3  # programs named in a reason
DATA_VOLUME = "/System/Volumes/Data/"  # another way to write a path in /Users
PATHS = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin"}

_ESCAPE = re.compile(rb"\\(x[0-9a-f]{2}|[\\bfnrt])")
_LETTERS = {b"\\": b"\\", b"b": b"\b", b"f": b"\f", b"n": b"\n", b"r": b"\r", b"t": b"\t"}
# lsof prints the other control characters as ^A and so on. That cannot be undone (a name can hold a real ^A), so a
# path to look for is written the same way.
_CONTROL = {c: f"^{chr(c + 64)}" for c in range(32) if c not in b"\b\f\n\r\t"}


@dataclass(frozen=True)
class Usage:
    """What was in use at one moment."""

    opened: frozenset[tuple[str, str]] | None  # (program, comparable path); None when it could not be checked
    apps: frozenset[str] | None  # bundle ids of the running apps; None when they were not asked for or not all known
    mounts: str | None  # the mount table in a comparable form; None when it could not be read
    names: frozenset[str] = frozenset()  # the running apps' names, as "Slack" for Slack.app

    def users_of(self, path: str | Path) -> list[str]:
        """The programs that run from `path` or have it or something in it open."""
        place = comparable(str(path))
        return sorted({program for program, name in self.opened or ()
                       if name == place or name.startswith(place + "/")})

    def mounted(self, path: str | Path) -> str | None:
        """Why `path` must be left alone because of a disk mounted at it or in it; None when there is none."""
        if self.mounts is None:
            return "cannot check which disks are mounted"
        # A line is "<disk> on <path> (<options>)". It is searched, not taken apart: a path may hold " (" itself.
        place = f" on {comparable(str(path))}"
        return MOUNTED if f"{place} (" in self.mounts or f"{place}/" in self.mounts else None

    def _apps_of(self, entry: str) -> list[str]:
        """The running apps an entry of the caches or logs may belong to. It is named after the bundle id of its app
        (perhaps with an ending, or a helper of the app runs), a word of it as "JetBrains", or the app's name. Too many
        matches do no harm: the entry is left alone."""
        entry = comparable(entry).removesuffix(".log")

        def fits(bundle_id: str) -> bool:
            app = comparable(bundle_id)
            return (app == entry or entry.startswith(app + ".") or app.startswith(entry + ".")
                    or entry in app.split(".")[1:])

        return (sorted(filter(fits, self.apps or ()))
                or sorted(name for name in self.names if comparable(name) == entry))

    def reason(self, path: str | Path, apps: Iterable[str] = (), entry: str | None = None) -> str | None:
        """Why `path` must be left alone; None when it is free. It belongs to the apps with these bundle ids, and to
        the one that its name `entry` hints at when it is an app's cache or log."""
        apps = set(apps)
        if self.opened is None or ((apps or entry) and self.apps is None):
            return CANNOT
        users = sorted(apps & (self.apps or set())) + (self._apps_of(entry) if entry else []) + self.users_of(path)
        if not users:
            return None
        more = f" and {len(users) - NAMED} more" if len(users) > NAMED else ""
        return f"in use by {', '.join(users[:NAMED])}{more}"


def snapshot(uid: int, lsof: str, ps: str, mount: str, with_apps: bool = True, timeout: float = TIMEOUT) -> Usage:
    """What is in use now. `lsof`, `ps` and `mount` are the programs to ask."""
    # lsof comes last: what is open changes the fastest, and a slow ps would make its answer old.
    running = _running(ps, timeout) if with_apps else None
    mounts = _mounts(mount, timeout)
    opened, programs = _opened(uid, lsof, timeout) or (None, {})
    apps, names = (_identify(running, programs) if running else None) or (None, frozenset())
    return Usage(opened, apps, mounts, names)


def _running(ps: str, timeout: float) -> list[tuple[bytes, str]] | None:
    """(pid, program path as it was started) of everything that runs; None when that is not known."""
    output = _run([ps, "-axww", "-o", "pid=", "-o", "comm="], timeout, codes=(0,), locale="en_US.UTF-8")
    lines = [line.split(None, 1) for line in (output or b"").splitlines()]
    if not lines or not all(len(line) == 2 and line[0].isdigit() for line in lines):
        return None
    return [(pid, os.fsdecode(program)) for pid, program in lines]


def _identify(running: list[tuple[bytes, str]], programs: dict[bytes, str]) -> tuple[frozenset[str], frozenset[str]] | None:
    """The bundle ids and the names of the running apps. A program inside several nested apps counts for each of them.
    `programs` has the real program path of the user's processes. None when an app that runs has no readable id: it
    could be any app."""
    ids: set[str] = set()
    names: set[str] = set()
    for path in {_real(pid, shown, programs) for pid, shown in running}:
        parts = path.split("/")
        bundles = ["/".join(parts[:n + 1]) for n, part in enumerate(parts[:-1]) if part.endswith(".app")]
        found = {i for i in map(_bundle_id, bundles) if i} if path.startswith("/") else set()
        if bundles and not found:
            return None
        ids |= found
        names |= {bundle.rsplit("/", 1)[1].removesuffix(".app") for bundle in bundles}
    return frozenset(ids), frozenset(names)


def _real(pid: bytes, shown: str, programs: dict[bytes, str]) -> str:
    """The full path of a program that ps shows with the path it was started by. A relative one is of no use, so
    lsof's answer for that process is taken, unless it names another program than an app ps shows."""
    program = programs.get(pid)
    if shown.startswith("/") or program is None:
        return shown
    end = os.path.normpath(shown)
    while end.startswith("../"):
        end = end.removeprefix("../")
    if ".app/" in shown and not comparable(program).endswith("/" + comparable(end)):
        return shown
    return program


def _bundle_id(bundle: str) -> str | None:
    for info in ("Contents/Info.plist", "Info.plist"):  # the second is where an iOS app has it
        try:
            with open(f"{bundle}/{info}", "rb") as f:
                value = plistlib.load(f).get("CFBundleIdentifier")
        except Exception:  # plistlib raises many kinds for a broken file; they all mean "no id"
            continue
        if isinstance(value, str) and value:
            return value
    return None


def _opened(uid: int, lsof: str, timeout: float) -> tuple[frozenset[tuple[str, str]], dict[bytes, str]] | None:
    """The open files, and the program file of each process by its pid."""
    # In the C locale it prints every non-ASCII byte as \xNN; ps would print another form there that cannot be undone.
    # lsof often exits 1 with good output, so it is judged by whether it lists this process, which surely runs.
    output = _run([lsof, "-nP", "-u", str(uid), "-F", "pcn"], timeout, codes=(0, 1))
    if output is None:
        return None
    me = str(os.getpid()).encode()
    opened, listed, pid, program, file = set(), False, b"", "", b""
    programs: dict[bytes, str] = {}
    for line in output.split(b"\n"):
        kind, value = line[:1], line[1:]
        if kind == b"p":
            pid, program = value, "a program"
        elif kind == b"c":
            program = _unescape(value)
        elif kind == b"f":
            file = value
        elif kind == b"n":
            if file == b"txt":  # the first one is the program itself, the others are its libraries
                programs.setdefault(pid, _unescape(value))
            if pid == me:
                listed = True
            else:
                opened.add((program, comparable(_unescape(value))))
    return (frozenset(opened), programs) if listed else None


def _mounts(mount: str, timeout: float) -> str | None:
    output = _run([mount], timeout, codes=(0,))
    table = comparable(os.fsdecode(output or b"").replace(f" on {DATA_VOLUME}", " on /"))
    return table if " on / (" in table else None  # the disk macOS runs from is always there


def _run(command: list[str], timeout: float, codes: tuple[int, ...], locale: str = "C") -> bytes | None:
    try:
        done = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              timeout=timeout, env=PATHS | {"LC_ALL": locale}, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout if done.returncode in codes else None


def _unescape(text: bytes) -> str:
    def plain(match: re.Match[bytes]) -> bytes:
        code = match[1]
        return bytes([int(code[1:], 16)]) if code[:1] == b"x" else _LETTERS[code]

    return os.fsdecode(_ESCAPE.sub(plain, text))


def comparable(path: str) -> str:
    """The path in a form that is equal for every way to write it: macOS disks ignore case, and accept a letter with
    an accent as one character or two."""
    if path.startswith(DATA_VOLUME):
        path = "/" + path.removeprefix(DATA_VOLUME)
    path = unicodedata.normalize("NFC", path.translate(_CONTROL)).casefold()
    return unicodedata.normalize("NFC", path)
