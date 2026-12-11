"""Helpers for the doctor mesh tests: a home with a real identity, peers.json and share.json, as dock writes them."""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for extra in (ROOT, ROOT / "tests", ROOT / "tests" / "doctor"):
    sys.path.insert(0, str(extra))

import doctorkit
from doctorkit import Blocker, find, report, seams, tree  # noqa: F401 - re-exported for the tests
from hostkit.mesh import identity
from hostkit.mesh.runner import Status


def mesh_store(tmp_path, *, peers=(), share=None, key=True, name="alpha"):
    """A DocStore whose home has mesh/ at 0755 with a real key and cert (made by identity._create)."""
    store = doctorkit.new_store(home=str(tmp_path / "home"))
    folder = Path(store.home) / "mesh"
    folder.mkdir(parents=True)
    folder.chmod(0o755)
    if key:
        identity._create(name, folder / "key.pem", folder / "cert.pem")
    if peers:
        data = {"peers": [peer(*p) if isinstance(p, tuple) else p for p in peers]}
        (folder / "peers.json").write_text(json.dumps(data))
    if share is not None:
        (folder / "share.json").write_text(json.dumps(share))
    return store


def peer(name, address="127.0.0.1", port=7000, fingerprint=None):
    return {
        "name": name,
        "fingerprint": fingerprint or f"SHA256:{name}",
        "address": address,
        "port": port,
        "proto": 1,
    }


def running(port=7000):
    return lambda store: Status(1, port, ["llm"], 0.0)


def mesh(checks):
    return [c for c in checks if c.group == "mesh"]
