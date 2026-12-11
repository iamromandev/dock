"""Helpers for the `dock doctor` tests: a store on a temp home, fake manifests, healthy seams, a tree snapshot."""

import collections
import contextlib
import io
import os
import sys
import tempfile
import threading
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from flowkit import FakeStore
from hostkit.store import Store
from src.commands import doctor

Usage = collections.namedtuple("Usage", "total used free")
GB = 1024**3


class DocStore(FakeStore):
    """A FakeStore that also reads the real config.toml of its home."""

    def config(self):
        return Store.config(self)  # type: ignore[arg-type]


def plugin(pid, port=None, health="/health", weights=False):
    server = SimpleNamespace(port=port, health=health) if port else None
    spec = SimpleNamespace(lock=[1, 2, 3]) if weights else None
    return SimpleNamespace(id=pid, version="1.0", server=server, weights=spec)


BRAIN, LLM = plugin("dev.dock.brain"), plugin("dev.dock.llm")


def new_store(*plugins, home=None) -> DocStore:
    home = home or tempfile.mkdtemp(prefix="dock-doctor-")
    return DocStore(BRAIN, LLM, *plugins, home=home)


def seams(**over):
    """Everything healthy; a test overrides the one thing it is about."""
    base = {
        "find_runtime": lambda store: "/usr/bin/docker",
        "run": lambda argv, timeout: (0, ""),
        "disk_usage": lambda path: Usage(100 * GB, 50 * GB, 50 * GB),
        "accepts": lambda port: False,
        "healthy": lambda port, path: True,
        "http_get": lambda url, timeout: 200,
        "missing": lambda spec, hub: [],
        "live_servers": lambda store: {},
        "hub": Path(tempfile.gettempdir()),
        "env": {},
    }
    return base | over


def report(store, ids=(), **over):
    return doctor.run_checks(store, list(ids), **seams(**over))


def find(checks, subject_part, group=None):
    return [c for c in checks if subject_part in c.subject and (group is None or c.group == group)]


def cmd(store, args=(), **over) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = doctor.cmd_doctor(store, list(args), **seams(**over))
    return code, out.getvalue(), err.getvalue()


class Blocker:
    """A fake that blocks until released (teardown must call release)."""

    def __init__(self):
        self.event = threading.Event()

    def __call__(self, *a, **k):
        self.event.wait(30)
        return (0, "")

    def release(self):
        self.event.set()


def tree(root: Path) -> dict:
    out = {}
    for here, dirs, files in os.walk(root):
        for name in dirs + files:
            p = Path(here, name)
            st = p.lstat()
            out[str(p.relative_to(root))] = (st.st_mode, None if p.is_dir() else p.read_bytes())
    return out
