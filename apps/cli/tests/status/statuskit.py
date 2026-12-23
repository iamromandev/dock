"""Helpers for the `dock status` tests: a store on a temp home, fake seams, a byte-level snapshot of the home."""

import contextlib
import io
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from flowkit import FakeStore
from hostkit.host.runtime import Result
from src.commands import status

FACTS = {"gpu": {"kind": "mps", "name": "Apple M3", "memory_mb": 32768}, "memory_total_mb": 32768}
ORDER = ["machine", "servers", "hosted apps", "queue", "schedule", "flow runs", "mesh peers", "sent jobs"]


def new_store() -> FakeStore:
    return FakeStore(home=tempfile.mkdtemp(prefix="dock-status-"))


class Docker:
    """A fake container runner: `ps` answers `out` with exit `code`."""

    def __init__(self, out: str = "", code: int = 0):
        self.out, self.code = out, code

    def run(self, args):
        return Result(self.code, self.out)


def app_line(name: str, port: int, status_text: str) -> str:
    return f'{{"name":"dock-{name}","status":"{status_text}","host":"{name}","port":"{port}","folder":"/x"}}'


def snap(store, *, local: bool = True, **seams) -> list[str]:
    seams.setdefault("facts", lambda: FACTS)
    seams.setdefault("available", lambda: 12000)
    seams.setdefault("healthy", lambda port, path: True)
    seams.setdefault("runner", Docker())
    seams.setdefault("clock", lambda: 1_000_000.0)
    return status.snapshot(store, local=local, **seams)


def section(lines: list[str], name: str) -> list[str]:
    """The header line of section `name` and its indented rows."""
    start = next(i for i, line in enumerate(lines) if line.startswith(f"{name}: "))
    end = start + 1
    while end < len(lines) and lines[end].startswith("  "):
        end += 1
    return lines[start:end]


def tree(home) -> dict[str, tuple[int, bytes]]:
    """Every path under home with its mode and bytes, so a created, changed or chmod-ed file shows."""
    return {
        str(p.relative_to(home)): (p.stat().st_mode, b"" if p.is_dir() else p.read_bytes())
        for p in sorted(Path(home).rglob("*"))
    }


def write_server(store, started: float = 1_000_000.0 - 75, port: int = 4321) -> None:
    """A servers.json with one live entry (this process)."""
    import json
    import os

    from hostkit import server

    pid = os.getpid()
    rec = {
        "pid": pid,
        "pgid": os.getpgid(pid),
        "port": port,
        "started": started,
        "lstart": server._fingerprint(pid),
    }
    (Path(store.home) / "servers.json").write_text(json.dumps({"dev.dock.x": rec}))


def run_cmd(store, args, **seams):
    out, err = io.StringIO(), io.StringIO()
    seams.setdefault("facts", lambda: FACTS)
    seams.setdefault("available", lambda: 12000)
    seams.setdefault("runner", Docker())
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = status.cmd_status(store, args, **seams)
    return code, out.getvalue(), err.getvalue()


@contextlib.contextmanager
def gate():
    """An Event blocking fakes wait on; always set at the end so no thread outlives the test."""
    ev = threading.Event()
    try:
        yield ev
    finally:
        ev.set()


FIVE = '[[steps]]\nplugin = "dev.dock.dm"\ncommand = "dm"\ninputs = { url = "http://x" }\n' * 5


def make_run(store, name: str, status: str | None, done: int, label: str = "five.flow.toml") -> None:
    """A kept flow run with a work folder and `done` finished steps; status None leaves it cut short."""
    from hostkit import flowruns

    runs = flowruns.Runs(store.home)
    runs.root.mkdir(parents=True, exist_ok=True)
    runs.work(name).mkdir(mode=0o700)
    runs.begin(
        name,
        label=label,
        kind="run",
        flow_text=FIVE,
        params={},
        in_dir=None,
        out_dir=str(store.home),
        in_source="current folder",
        out_source="current folder",
        start_dir=str(store.home),
        keep=False,
    )
    for n in range(1, done + 1):
        runs.step_done(name, n, {"ok": True})
    if status:
        runs.finish(name, status, done + 1 if status == "failed" else None, "boom" if status else None)


def write_mesh(store, peers: list[tuple[str, str]], sent: list[dict] | None = None) -> None:
    """<home>/mesh/peers.json (name, fingerprint pairs) and, when given, sent.json, written as plain files."""
    import json

    folder = Path(store.home) / "mesh"
    folder.mkdir(mode=0o700, exist_ok=True)
    rows = [
        {"name": n, "fingerprint": fp, "address": "10.0.0.1", "port": 7900, "proto": 1} for n, fp in peers
    ]
    (folder / "peers.json").write_text(json.dumps({"peers": rows}))
    if sent is not None:
        (folder / "sent.json").write_text(json.dumps(sent))


def record(peer_fp: str, peer_name: str, n: int, label: str, status: str | None = "running") -> dict:
    return {
        "peer_fp": peer_fp,
        "peer_name": peer_name,
        "n": n,
        "label": label,
        "out_dir": "/o",
        "sent": 999_900.0,
        "last": {"status": status} if status else None,
    }
