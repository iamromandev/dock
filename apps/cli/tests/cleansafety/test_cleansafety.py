"""dock clean, second review: what another dock home pins, runs or uses is never cleaned from under it, and what
cannot be read stops the kind instead of reading as "nothing there"."""

import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from hostkit import hubpins

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "clean"))

from cleankit import (
    C1,
    C2,
    FakeRuntime,
    clean_a,
    clean_plugin,
    clean_record,
    clean_store,
    clean_tree,
    run_clean,
)


@pytest.fixture
def env(tmp_path):
    """(store, hub): dev.t.w pins org/a at C1; this home's record says it pinned C2 before; org/a holds C1 + C2."""
    store = clean_store(tmp_path)
    hub = tmp_path / "hub"
    clean_plugin(store, tmp_path, "dev.t.w", {"org/a": C1})
    clean_record(hub, store.home, {"org/a": {C1, C2}})
    clean_a(hub)
    return store, hub


def test_a_home_that_cannot_be_looked_at_skips_weights_instead_of_counting_as_missing(env, tmp_path):
    # bug: EACCES/EIO on another home reads as "missing", so its pins stop protecting and its servers go unchecked
    store, hub = env
    locked = tmp_path / "locked"
    home = locked / "home"
    home.mkdir(parents=True)
    clean_record(hub, home, {"org/a": {C2}})
    before = clean_tree(hub)
    locked.chmod(0)
    try:
        code, lines = run_clean(store, hub, ["weights", "--yes"])
    finally:
        locked.chmod(0o755)
    assert code == 1
    assert lines[0].startswith(f"weights: skipped: cannot tell whether {home.resolve()} exists: ")
    assert clean_tree(hub) == before


def test_a_missing_homes_record_still_protects_and_says_which_file_to_delete(env, tmp_path):
    # bug: a home on an unmounted disk (or a moved one) loses its pins, so its revisions are deleted
    store, hub = env
    home = tmp_path / "gone-home"
    home.mkdir()
    clean_record(hub, home, {"org/a": {C2}})
    record = hubpins.record_path(hub, home)
    home.rmdir()
    code, lines = run_clean(store, hub, ["weights", "--dry-run"])
    assert code == 0
    assert lines[0] == "weights: 0 revisions of 0 repos, 0 B"
    assert (
        f"  record of missing home {home.resolve()} still protects 1 revision; delete {record} if that home is gone"
        in lines
    )


@pytest.mark.parametrize("damaged", ["serve.json", "share.json"])
def test_a_damaged_gateway_state_or_share_setting_skips_weights(env, damaged):
    # bug: a damaged serve.json reads as "no gateway", or a damaged share.json of a running gateway as "off"
    from hostkit.pidstart import fingerprint

    store, hub = env
    mesh = store.home / "mesh"
    mesh.mkdir()
    serve = {"pid": os.getpid(), "lstart": fingerprint(os.getpid()), "port": 1, "servers": [], "started": 0.0}
    (mesh / "serve.json").write_text("{nope" if damaged == "serve.json" else json.dumps(serve))
    (mesh / "share.json").write_text("{nope")
    before = clean_tree(hub)
    code, lines = run_clean(store, hub, ["weights", "--yes"], live_servers=None, gateway_shares_weights=None)
    assert code == 1
    assert lines[0].startswith(f"weights: skipped: cannot read {damaged}: ")
    assert clean_tree(hub) == before


@pytest.mark.parametrize("holds_lock", [True, False])
def test_a_gateway_that_cannot_be_checked_skips_weights(env, monkeypatch, holds_lock):
    # bug: `ps` fails, so a gateway that is sharing weights reads as stopped and the weights it reads are deleted; or
    # the record of a dead gateway (nothing holds its lock) keeps weights from ever being cleaned
    from hostkit import pidstart
    from hostkit.mesh import runner

    store, hub = env
    mesh = store.home / "mesh"
    mesh.mkdir()
    lstart = pidstart.fingerprint(os.getpid())
    serve = {"pid": os.getpid(), "lstart": lstart, "port": 1, "servers": [], "started": 0.0}
    (mesh / "serve.json").write_text(json.dumps(serve))
    (mesh / "share.json").write_text(json.dumps({"weights": True}))
    before = clean_tree(hub)
    monkeypatch.setattr(pidstart, "fingerprint", lambda pid: None)
    lock = runner._lock(store)
    if not holds_lock:
        os.close(lock)
    try:
        code, lines = run_clean(store, hub, ["weights", "--yes"], live_servers=None, gateway_shares_weights=None)
    finally:
        if holds_lock:
            os.close(lock)
    assert code == (1 if holds_lock else 0)
    assert lines[0].startswith("weights: skipped: the mesh gateway") == holds_lock
    assert (clean_tree(hub) == before) == holds_lock


@pytest.mark.parametrize("index", ["installs it", "is damaged"])
def test_images_installed_in_another_recorded_home_are_kept(env, tmp_path, index):
    # bug: cleaning one home removes an image another home has installed (images are shared on the machine), or an
    # unreadable index of another home reads as "nothing installed"
    store, hub = env
    other = tmp_path / "other-home"
    other.mkdir()
    clean_record(hub, other, {})
    entry = {"dev.t.gone": {"version": "2.0", "path": "/x"}}
    (other / "index.json").write_text(json.dumps(entry) if index == "installs it" else "{nope")
    rt = FakeRuntime(images=["dock/dev.t.gone:2.0", "dock/dev.t.old:1"], home=store.home)
    code, lines = run_clean(store, hub, ["leftovers", "--dry-run"], run=rt)
    if index == "installs it":
        assert code == 0
        assert lines[:2] == ["leftovers: 1 image, 0 data folders, 1 kB", "  dock/dev.t.old:1  1 kB"]
        assert f"  dock/dev.t.gone:2.0 kept: used by {other.resolve()}" in lines
    else:
        assert code == 1
        assert any(
            ln.startswith(f"  images: skipped: cannot read {other.resolve()}'s plugin index: ")
            for ln in lines
        )
    assert not [c for c in rt.calls if c[1:3] == ["image", "rm"]]


def test_a_data_folder_is_not_deleted_through_a_data_root_swapped_for_a_link(env, tmp_path):
    # bug: data/ is replaced by a link while the prompt waits, and the delete follows it out of the dock home
    store, hub = env
    (store.data_root / "dev.t.gone").mkdir()
    elsewhere = tmp_path / "elsewhere"
    (elsewhere / "dev.t.gone").mkdir(parents=True)
    (elsewhere / "dev.t.gone" / "keep.txt").write_text("mine")

    def answer(question):
        store.data_root.rename(tmp_path / "old-data")
        store.data_root.symlink_to(elsewhere)
        return "y"

    code, lines = run_clean(store, hub, ["leftovers"], ask=answer)
    assert code == 1 and "refusing to delete" in lines[-2]
    assert (elsewhere / "dev.t.gone" / "keep.txt").read_text() == "mine"


def test_plugin_update_refreshes_this_homes_record(tmp_path, monkeypatch, scratch_hub):
    # bug: an update that changes the pinned revision leaves the old pin recorded, so another home deletes the new one
    from hostkit import catalog

    from src import main as cli

    store = clean_store(tmp_path)
    src_home = clean_store(tmp_path / "src-home")
    old = clean_plugin(src_home, tmp_path / "v1", "dev.t.w", {"org/a": C1}, version="1.0.0")
    assert cli.install_from(store, old) == 0
    new = clean_plugin(src_home, tmp_path / "v2", "dev.t.w", {"org/a": C2}, version="2.0.0")
    c = SimpleNamespace(
        status="update", plugin_id="dev.t.w", old="1.0.0", new="2.0.0", folder=new, message=""
    )
    monkeypatch.setattr(catalog, "check_updates", lambda store, ids: [c])
    assert cli.cmd_plugin_update(store, ["--yes"], interactive=False) == 0
    (rec,) = hubpins.read_all(scratch_hub)
    assert rec.pinned == {"org/a": {C2}}
