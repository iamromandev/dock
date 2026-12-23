"""What the tests share: a home folder of their own, fake system programs and a clock they move by hand. Nothing here
or in a test ever names the real home folder or the real Trash."""

import os
import stat
from pathlib import Path

import scans


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def fill(path: Path, *sizes: int) -> Path:
    """A folder holding one file per size."""
    path.mkdir(parents=True, exist_ok=True)
    for n, size in enumerate(sizes):
        (path / f"f{n}").write_bytes(b"x" * size)
    return path


def disk(*paths: Path) -> int:
    """The space these files and folders use themselves, counted by hand."""
    return sum(os.lstat(p).st_blocks * 512 for p in paths)


def tree(root: Path) -> list:
    """Everything below `root`, to see that nothing changed."""
    return sorted((str(p), p.lstat().st_ino, p.lstat().st_mode, p.lstat().st_mtime_ns) for p in [root, *root.rglob("*")])


def scan(home: Path, usage, start, **options) -> tuple[dict, list]:
    """What a scan of `home` finds, `start` having begun it on the new Scans, and its items as the helper keeps them.
    `usage` is what is in use; the options go to Scans."""
    s = scans.Scans(home, Clock(), ("darwin", "15.0"), lambda with_apps: usage, os.getuid(), **options)
    scan_id = start(s)
    s.join(30)
    found = s.poll(scan_id)
    return found, [s.take(i["id"]) for i in found["items"]]


def script(path: Path, body: str) -> str:
    path.write_text(f"#!/bin/sh\n{body}\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return str(path)


class Tools:
    """Fake `lsof`, `ps` and `trash` programs. The fakes read what to answer from files that a test can change while
    the helper runs."""

    def __init__(self, folder: Path):
        folder.mkdir()
        self.opened, self.running, self.trashed = folder / "opened", folder / "running", folder / "trashed"
        self.trashed.mkdir()
        self.opened.write_text("")
        self.running.write_text("/sbin/launchd\n")
        # Like the real one, lsof lists the process that started it, and often exits 1 with good output.
        self.lsof = script(folder / "lsof", f"printf 'p%s\\ncpython\\nfcwd\\nn/\\n' $PPID; cat '{self.opened}'; exit 1")
        self.ps = script(folder / "ps", f"sed -E '/^ *[0-9]+ /!s/^/1 /' '{self.running}'")
        self.mounted = folder / "mounted"
        self.mounted.write_text("/dev/disk3s1s1 on / (apfs, sealed, local, read-only)\n")
        self.mount = script(folder / "mount", f"cat '{self.mounted}'")
        self.trash = script(folder / "trash", f'[ "$1" = -s ] && [ $# = 2 ] && mv "$2" \'{self.trashed}\'')

    def open(self, path, program="uv", pid=99999):
        """From now on `program` has `path` open."""
        with self.opened.open("a") as f:
            f.write(f"p{pid}\nc{program}\nf3\nn{path}\n")

    def mount_at(self, path):
        """From now on another disk is mounted at `path`."""
        with self.mounted.open("a") as f:
            f.write(f"/dev/disk9s1 on {path} (apfs, local, nodev)\n")

    def run_app(self, bundle: Path, info: bytes | None, program="Contents/MacOS/app"):
        """From now on the app `bundle` runs, with `info` as its Info.plist."""
        (bundle / "Contents").mkdir(parents=True)
        if info is not None:
            (bundle / "Contents" / "Info.plist").write_bytes(info)
        with self.running.open("a") as f:
            f.write(f"{bundle}/{program}\n")
