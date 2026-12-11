"""The read-only mesh helpers dock doctor uses: they read, and never create, chmod, lock or unlink."""

import datetime
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from hostkit.mesh import identity as ident
from hostkit.mesh import runner
from hostkit.mesh.wire import MeshError


def _tree(root: Path) -> dict:
    out = {str(root): oct(root.lstat().st_mode)}
    for here, dirs, files in os.walk(root):
        for name in dirs + files:
            p = Path(here, name)
            out[str(p)] = (oct(p.lstat().st_mode), None if p.is_dir() else p.read_bytes())
    return out


def _home(tmp_path) -> tuple[SimpleNamespace, Path]:
    home = tmp_path / "home"
    folder = home / "mesh"
    folder.mkdir(parents=True)
    folder.chmod(0o755)
    ident._create("alpha", folder / "key.pem", folder / "cert.pem")
    (folder / "key.pem").chmod(0o640)  # a load_or_create would tighten this to 0600
    return SimpleNamespace(home=home), folder


def test_read_only_returns_the_identity_and_the_expiry(tmp_path):
    # bug: a wrong fingerprint/name, or an expiry that is naive or far from the cert's
    store, _ = _home(tmp_path)
    me = ident.read_only(store)
    assert me.name == "alpha" and me.fingerprint.startswith("SHA256:")
    end = ident.cert_expiry(me)
    assert end.tzinfo is not None
    left = end - datetime.datetime.now(datetime.UTC)
    assert datetime.timedelta(days=ident.VALID_DAYS - 1) < left <= datetime.timedelta(days=ident.VALID_DAYS)


def test_read_only_fails_when_missing_or_damaged(tmp_path):
    # bug: a missing identity is silently created, or a damaged one is read as fine
    store = SimpleNamespace(home=tmp_path / "none")
    with pytest.raises(MeshError):
        ident.read_only(store)
    store, folder = _home(tmp_path)
    (folder / "cert.pem").write_bytes(b"junk")
    with pytest.raises(MeshError):
        ident.read_only(store)
    assert not (tmp_path / "none").exists()


def _write_state(folder: Path, pid: int, lstart):
    state = {"pid": pid, "lstart": lstart, "port": 7000, "servers": ["llm"], "started": 1.0}
    (folder / "serve.json").write_text(json.dumps(state))


def test_peek_reports_a_live_gateway_and_none_otherwise(tmp_path):
    # bug: peek returns a dead gateway as running, or never finds the state file
    store, folder = _home(tmp_path)
    assert runner.peek(store) is None
    me = os.getpid()
    _write_state(folder, me, runner.pidstart.fingerprint(me))
    st = runner.peek(store)
    assert st is not None and st.pid == me and st.port == 7000
    _write_state(folder, me, "not my start time")
    assert runner.peek(store) is None
    (folder / "serve.json").write_text("{broken")
    assert runner.peek(store) is None


def test_the_helpers_change_nothing_in_the_tree(tmp_path):
    # bug: a chmod, a mkdir, a lock file or an unlink of dead state sneaks into a read
    store, folder = _home(tmp_path)
    _write_state(folder, 2**22 + 12345, "gone")
    before = _tree(tmp_path)
    me = ident.read_only(store)
    ident.cert_expiry(me)
    assert runner.peek(store) is None
    assert _tree(tmp_path) == before
    assert (folder / "serve.json").exists()
    runner.peek(SimpleNamespace(home=tmp_path / "other"))
    assert not (tmp_path / "other").exists()
