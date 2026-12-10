"""Shared data and helpers for the mesh job tests (imported by name: `tests` is on the pythonpath)."""

import hashlib
import json
import struct

PLUGIN = "dev.dock.x"  # the id differs from its command name, as most real plugins do
COMMAND = "x"
ARG0 = f"{PLUGIN}:{COMMAND}"  # what a job's first word is: the one form `store.resolve` takes for an id
INSTALLED = {PLUGIN: "1.0"}
OWNER = "a1" * 32
OTHER = "b2" * 32


def install_plugin(store) -> None:
    """PLUGIN 1.0 with the command COMMAND, installed in `store` as `dock plugin install` would (no runtime needed)."""
    import tempfile
    from pathlib import Path

    root = Path(tempfile.mkdtemp(prefix="jobplugin-")) / "x"
    root.mkdir()
    (root / "plugin.toml").write_text(
        f'id = "{PLUGIN}"\nversion = "1.0"\napi_version = "2"\ndescription = "a sample"\n\n'
        '[run]\ncontainer = { cmd = "python3", args = ["/plugin/main.py"] }\n\n'
        f'[[commands]]\nname = "{COMMAND}"\nsummary = "do x"\n'
    )
    (root / "Dockerfile").write_text("FROM scratch\n")
    store.install(root)


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def entry(rel: str, data: bytes, root: str = "in") -> dict:
    return {"root": root, "rel": rel, "size": len(data), "sha256": sha(data)}


def request(files: list[dict] | None = None, **over) -> dict:
    """A valid jsubmit body for a command job calling PLUGIN; keyword arguments replace fields."""
    base = {
        "label": "dub talk.mp4",
        "kind": "command",
        "args": [ARG0, "run", {"file": 0}] if files else [ARG0, "run"],
        "files": files or [],
        "needs": [[PLUGIN, "1.0"]],
        "grants": None,
        "flow": None,
        "has_in": True,
    }
    return {**base, **over}


def read_exact(tls, n: int) -> bytes:
    data = b""
    while len(data) < n:
        chunk = tls.recv(min(65536, n - len(data)))
        if not chunk:
            raise EOFError(f"closed after {len(data)} of {n} bytes")
        data += chunk
    return data


def body(request_obj) -> bytes:
    return json.dumps(request_obj, separators=(",", ":")).encode()


def frame(obj: dict) -> bytes:
    raw = json.dumps(obj, separators=(",", ":")).encode()
    return struct.pack(">H", len(raw)) + raw


def queue_job(js, owner: str = OWNER, name: str = "talk.mp4", data: bytes = b"hello talk", **over) -> int:
    """A job with one uploaded input file, started (queued)."""
    n = js.create(owner, request([entry(name, data)], **over))
    js.put(n, owner, 0, [data])
    js.start(n, owner)
    return n


def wait_for(predicate, seconds: float = 10.0):
    """The first truthy value of predicate() within `seconds`; fails the test otherwise."""
    import time

    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.02)
    raise AssertionError("timed out waiting")


def make_job(tmp_path, *, needs=None, data: bytes = b"hello talk", name: str = "talk.mp4", extra_args=()):
    """A command job calling PLUGIN with one input file `name` (an upload from tmp_path/work/in)."""
    from hostkit.mesh.jobclient import build_job

    cwd = tmp_path / "work"
    (cwd / "in").mkdir(parents=True, exist_ok=True)
    (cwd / "out").mkdir(exist_ok=True)
    (cwd / "in" / name).write_bytes(data)
    return build_job(
        [ARG0, "run", f"in/{name}", *extra_args],
        cwd=cwd,
        in_dir=cwd / "in",
        out_dir=cwd / "out",
        in_given=False,
        needs=needs if needs is not None else [(PLUGIN, "1.0")],
    )
