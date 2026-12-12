"""hubpins: each dock home's record of the HF revisions it pins now and has ever pinned, kept beside the shared hub."""

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from hostkit import hubpins

R1, R2, R3 = "1" * 40, "2" * 40, "3" * 40


@pytest.fixture
def hub(tmp_path) -> Path:
    h = tmp_path / "hf" / "hub"
    h.mkdir(parents=True)
    return h


def test_write_keeps_one_atomic_record_per_home_beside_the_hub_and_seen_only_grows(hub, tmp_path):
    # bug: the record lands inside the hub, pinned is merged instead of replaced, or seen forgets an old pin
    home = tmp_path / "home"
    home.mkdir()
    hubpins.write(hub, home, {"org/a": {R1}})
    hubpins.write(hub, home, {"org/a": {R2}})
    names = {hashlib.sha256(h.encode()).hexdigest()[:16] + ".json" for h in (str(home.resolve()),)}
    names |= {hashlib.sha256(str(home.resolve()).casefold().encode()).hexdigest()[:16] + ".json"}
    path = hubpins.record_path(hub, home)
    assert path.parent == hub.parent / "dock-pins" and path.name in names
    assert json.loads(path.read_text()) == {
        "home": str(home.resolve()),
        "pinned": {"org/a": [R2]},
        "seen": {"org/a": [R1, R2]},
    }
    assert sorted(p.name for p in path.parent.iterdir()) == [path.name, path.with_suffix(".lock").name]
    assert list(hub.iterdir()) == []


@pytest.mark.parametrize("damage", ["json", "shape", "renamed"])
def test_a_damaged_record_of_any_home_cannot_be_read(hub, tmp_path, damage):
    # bug: a broken or misfiled record reads as "pins nothing", so its home's pinned revisions become deletable
    hubpins.write(hub, tmp_path, {"org/a": {R1}})
    other = hubpins.record_path(hub, tmp_path / "other")
    other.write_text(
        {
            "json": "{nope",
            "shape": json.dumps({"home": str(tmp_path / "other"), "pinned": {"org/a": R1}, "seen": {}}),
            "renamed": json.dumps({"home": "/somewhere/else", "pinned": {}, "seen": {}}),
        }[damage]
    )
    with pytest.raises(hubpins.PinsError, match="damaged"):
        hubpins.read_all(hub)


def test_forget_seen_drops_only_the_deleted_revisions_matching_case_insensitively(hub, tmp_path):
    # bug: forget drops other revisions, or misses the repo when the deleted item's name differs in case
    hubpins.write(hub, tmp_path, {"Org/A": {R1, R2}, "org/b": {R3}})
    hubpins.write(hub, tmp_path, {"org/b": {R3}})
    hubpins.forget_seen(hub, tmp_path, {"org/a": {R2}})
    (rec,) = hubpins.read_all(hub)
    assert rec.seen == {"Org/A": {R1}, "org/b": {R3}}
    assert rec.pinned == {"org/b": {R3}}


def _store(tmp_path: Path, plugins: dict[str, dict[str, str] | None]) -> SimpleNamespace:
    """A store stand-in whose index lists `plugins` (id -> pins, or None for one whose manifest cannot be read)."""

    def get(pid, any_api=False):
        pins = plugins[pid]
        if pins is None:
            raise ValueError("damaged plugin.toml")
        hf = tuple(SimpleNamespace(repo=r, revision=v) for r, v in pins.items())
        return SimpleNamespace(id=pid, weights=SimpleNamespace(hf=hf, lock=()))

    return SimpleNamespace(home=tmp_path / "home", index=lambda: {pid: {} for pid in plugins}, get=get)


def test_refresh_records_installed_pins_and_an_unreadable_plugin_keeps_what_was_pinned(hub, tmp_path):
    # bug: a plugin that cannot be read drops its pins from the record, so another home's clean deletes them
    (tmp_path / "home").mkdir()
    hubpins.refresh(_store(tmp_path, {"dev.a": {"org/a": R1}, "dev.b": {"org/b": R2}}), hub)
    rec = hubpins.refresh(_store(tmp_path, {"dev.a": {"org/a": R3}, "dev.b": None}), hub)
    assert rec is not None and rec.pinned == {"org/a": {R1, R3}, "org/b": {R2}}
    assert hubpins.read_all(hub)[0].pinned == rec.pinned


def test_refresh_only_warns_when_the_record_cannot_be_written(tmp_path):
    # bug: a read-only or broken cache folder makes install, fetch or clean crash instead of warning
    (tmp_path / "hf").write_text("a file where the cache folder should be")
    warned = []
    rec = hubpins.refresh(_store(tmp_path, {"dev.a": {"org/a": R1}}), tmp_path / "hf" / "hub", warned.append)
    assert rec is None
    assert len(warned) == 1 and warned[0].startswith("dock: could not record the pinned model weights: ")


def test_pull_records_the_plugins_pins_before_anything_else(hub, tmp_path, monkeypatch):
    # bug: the weights fetch path does not record pins, so a revision dock downloads is never cleanable (or a
    # revision dock pinned is not known to other homes)
    from hostkit.mesh import pull

    store = _store(tmp_path, {"dev.a": {"org/a": R1}})
    store.home.mkdir()
    real_get = store.get

    def get(pid, any_api=False):
        m = real_get(pid)
        m.weights = SimpleNamespace(hf=m.weights.hf, lock=(), files=())
        return m

    store.get = get
    pull.pull(store, "dev.a", hub=hub)
    (rec,) = hubpins.read_all(hub)
    assert rec.pinned == {"org/a": {R1}}


def test_running_a_plugin_refreshes_the_record_and_a_failure_only_warns(tmp_path, monkeypatch):
    # bug: a home whose plugins were installed before records existed is never recorded (only install/fetch write),
    # or a record that cannot be written breaks the plugin run
    from hostkit import lifecycle, weights
    from hostkit.store import Store

    store = Store(tmp_path / "home")
    store.index_path.write_text("{}")
    warned = []
    ui = SimpleNamespace(begin=lambda: None, end=lambda: None, warn=warned.append)
    monkeypatch.setattr(lifecycle.Session, "_run", lambda self, *a: {"exit_code": 0})
    session = lifecycle.Session(store, lambda pid: ui)
    try:
        assert session.invoke(SimpleNamespace(id="dev.a"), "go", []) == 0
        assert hubpins.record_path(weights.HUB, store.home).is_file()
        monkeypatch.setattr(hubpins, "_write", lambda *a: (_ for _ in ()).throw(OSError("read-only")))
        assert session.invoke(SimpleNamespace(id="dev.a"), "go", []) == 0
    finally:
        session.close()
    assert any("could not record the pinned model weights" in w for w in warned)


def test_two_writers_of_one_home_lose_nothing(hub, tmp_path, monkeypatch):
    # bug: two dock commands of one home write at once; each reads the old record and the later save drops the
    # other's revision from `seen` (it stays on disk but no record says dock ever pinned it)
    import threading
    import time

    real_save, paused, go = hubpins._save, threading.Event(), threading.Event()

    def slow_save(hub_, rec):
        if rec.pinned == {"org/a": {R1}} and not paused.is_set():
            paused.set()
            go.wait(5)
        real_save(hub_, rec)

    monkeypatch.setattr(hubpins, "_save", slow_save)
    first = threading.Thread(target=hubpins.write, args=(hub, tmp_path, {"org/a": {R1}}))
    first.start()
    assert paused.wait(5)
    second = threading.Thread(target=hubpins.write, args=(hub, tmp_path, {"org/a": {R2}}))
    second.start()
    time.sleep(0.3)  # the second writer reads now unless the first holds the home's lock
    go.set()
    first.join(5)
    second.join(5)
    (rec,) = hubpins.read_all(hub)
    assert rec.seen == {"org/a": {R1, R2}}


def test_a_fifo_named_like_a_record_is_damaged_not_a_hang(hub, tmp_path):
    # bug: opening a FIFO in dock-pins blocks forever, so `dock clean` (or a plugin run) hangs
    import os

    hubpins.write(hub, tmp_path, {})
    os.mkfifo(hubpins.records_dir(hub) / "0123456789abcdef.json")
    with pytest.raises(hubpins.PinsError, match="not a regular file"):
        hubpins.read_all(hub)
    (tmp_path / "other").mkdir()
    fifo_own = hubpins.record_path(hub, tmp_path / "other")
    os.mkfifo(fifo_own)
    hubpins.write(hub, tmp_path / "other", {"org/a": {R1}})
    assert hubpins.read(fifo_own).pinned == {"org/a": {R1}}


def test_an_unchanged_record_is_not_rewritten_and_stale_temp_files_are_swept(hub, tmp_path):
    # bug: every plugin run rewrites the record (slow, wears the disk), or temp files of crashed writers pile up
    import os
    import time

    hubpins.write(hub, tmp_path, {"org/a": {R1}})
    path = hubpins.record_path(hub, tmp_path)
    stale = path.parent / f".{path.name}.dead.tmp"
    stale.write_text("x")
    old = time.time() - 7200
    os.utime(stale, (old, old))
    before = path.stat().st_ino, path.stat().st_mtime_ns
    hubpins.write(hub, tmp_path, {"org/a": {R1}})
    assert (path.stat().st_ino, path.stat().st_mtime_ns) == before
    hubpins.write(hub, tmp_path, {"org/a": {R2}})
    assert not stale.exists()


def test_one_home_reached_through_differently_cased_paths_has_one_record(hub, tmp_path):
    # bug: on a case-insensitive disk /x/Home and /x/home are one dock home with two records, so the older one keeps
    # protecting (or stops protecting) on its own
    home = tmp_path / "Home"
    home.mkdir()
    other_case = tmp_path / "hOME"
    if not other_case.exists():
        pytest.skip("case-sensitive filesystem: the two paths are two homes")
    assert hubpins.record_path(hub, home) == hubpins.record_path(hub, other_case)
