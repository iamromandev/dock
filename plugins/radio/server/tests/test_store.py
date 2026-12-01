import json
import stat
from pathlib import Path

import pytest

import store

ST = {"name": "Jazz", "url": "http://a.example/s", "country": "FR", "tags": "jazz", "bitrate": 128}


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    store.set_last([])
    return tmp_path


def path(home):
    return home / ".config" / "dock" / "radio.json"


def test_favorites_start_empty_and_survive_a_reload(home):
    assert store.favorites() == []
    store.add("Jazz", ST)
    assert store.favorites() == [{"name": "Jazz", "station": ST}]
    assert json.loads(path(home).read_text()) == [{"name": "Jazz", "station": ST}]
    assert path(home).parent.is_dir()


def test_add_rejects_a_duplicate_name_but_names_are_case_sensitive():
    store.add("Jazz", ST)
    with pytest.raises(store.Conflict):
        store.add("Jazz", ST)
    store.add("jazz", ST)
    assert [f["name"] for f in store.favorites()] == ["Jazz", "jazz"]


def test_add_refuses_more_than_200():
    for i in range(200):
        store.add(f"s{i}", ST)
    with pytest.raises(store.Full):
        store.add("one more", ST)
    assert len(store.favorites()) == 200


def test_remove_deletes_by_name_and_reports_unknown_names():
    store.add("a", ST)
    store.add("b", ST)
    store.remove("a")
    assert [f["name"] for f in store.favorites()] == ["b"]
    with pytest.raises(store.NotFound):
        store.remove("a")


def test_write_is_atomic_durable_and_leaves_no_temp_files(home, monkeypatch):
    store.add("a", ST)
    events = []
    real_replace, real_fsync = store.os.replace, store.os.fsync

    def replace(src, dst):
        events.append(("replace", Path(src).parent, Path(dst)))
        real_replace(src, dst)

    def fsync(fd):
        events.append("fsync dir" if stat.S_ISDIR(store.os.fstat(fd).st_mode) else "fsync file")
        real_fsync(fd)

    monkeypatch.setattr(store.os, "replace", replace)
    monkeypatch.setattr(store.os, "fsync", fsync)
    store.add("b", ST)
    # the temp file (same dir) is flushed to disk, renamed over the file, then the directory entry is flushed
    assert events == ["fsync file", ("replace", path(home).parent, path(home)), "fsync dir"]
    assert [p.name for p in path(home).parent.iterdir()] == ["radio.json"]


def test_the_config_dir_is_created_private_but_an_existing_one_keeps_its_mode(home, monkeypatch):
    store.add("a", ST)
    assert stat.S_IMODE(path(home).parent.stat().st_mode) == 0o700
    other = home / "other"
    (other / ".config" / "dock").mkdir(parents=True)
    (other / ".config" / "dock").chmod(0o755)
    monkeypatch.setenv("HOME", str(other))
    store.add("a", ST)
    assert stat.S_IMODE((other / ".config" / "dock").stat().st_mode) == 0o755


def bad_files(home):
    return sorted(p.read_bytes() for p in path(home).parent.glob("radio.json.bad-*"))


def test_damaged_files_are_each_moved_aside_under_a_new_name_and_replaced(home, capsys):
    path(home).parent.mkdir(parents=True)
    junks = ["{not json", '{"a": 1}', '[{"name": 5}]', '[{"name": "x"}]', "\xff\xfe"]
    for junk in junks:
        path(home).write_bytes(junk.encode("latin-1"))
        assert store.favorites() == [], junk
        assert "radio.json.bad-" in capsys.readouterr().err
    assert bad_files(home) == sorted(j.encode("latin-1") for j in junks)  # none overwritten
    store.add("a", ST)
    assert [f["name"] for f in store.favorites()] == ["a"]


def test_a_read_error_is_not_a_damaged_file(home):
    path(home).mkdir(parents=True)  # reading a directory fails with an OSError, not with bad JSON
    with pytest.raises(OSError):
        store.favorites()
    assert path(home).is_dir() and bad_files(home) == []


def test_last_search_is_kept_in_memory_and_capped_at_20(home):
    assert store.last() == []
    store.set_last([ST] * 20)
    assert store.last() == [ST] * 20
    with pytest.raises(store.Full):
        store.set_last([ST] * 21)
    assert store.last() == [ST] * 20
    assert not path(home).exists()
