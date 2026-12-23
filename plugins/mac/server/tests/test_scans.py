"""Scans and the ids they hand out."""

import os
import threading

import pytest

import scans
import sizes
from inuse import Usage
from rig import Clock, disk, fill, tree

MAC = ("darwin", "15.0")
FREE = Usage(frozenset(), frozenset(), "")
ALL = ["dev", "brew", "xcode"]


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def make(home, clock):
    def make(snapshot=lambda apps: FREE, platform=MAC):
        return scans.Scans(home, clock, platform, snapshot, os.getuid())
    return make


def scan(s, categories=ALL):
    scan_id = s.start(categories)
    s.join(30)
    found = s.poll(scan_id)
    assert found["done"]
    return found


def test_a_scan_lists_the_caches_largest_first_and_changes_nothing(home, make):
    maven = fill(home / ".m2/repository", 200_000)
    uv = fill(home / ".cache/uv", 90_000)
    brew = fill(home / "Library/Caches/Homebrew", 10)
    os.link(uv / "f0", uv / "again")
    fill(home / "Documents", 10)
    before = tree(home)
    found = scan(make())
    assert tree(home) == before
    assert [(i["category"], i["name"], i["path"], i["size"], i["state"]) for i in found["items"]] == [
        ("dev", "Maven", str(maven), disk(maven, maven / "f0"), "not selected"),
        ("dev", "uv", str(uv), disk(uv, uv / "f0"), "selected"),
        ("brew", "Homebrew", str(brew), disk(brew, brew / "f0"), "selected"),
    ]
    assert (found["skipped"], found["more"]) == ([], 0)  # a place that does not exist is not mentioned
    assert [i["name"] for i in scan(make(), ["brew"])["items"]] == ["Homebrew"]


def test_what_cannot_be_offered_is_reported_and_the_rest_listed(home, make):
    fill(home / ".cache/uv", 10)
    (home / "go/pkg").mkdir(parents=True)
    (home / "go/pkg/mod").write_text("a file")
    locked = fill(home / ".konan", 10)
    linked = home / ".gradle"
    linked.symlink_to(fill(home / "elsewhere/caches", 10).parent)
    locked.chmod(0)
    try:
        found = scan(make())
    finally:
        locked.chmod(0o700)
    assert [i["name"] for i in found["items"]] == ["uv"]
    assert found["skipped"] == [
        {"path": str(home / "go/pkg/mod"), "reason": "not a folder"},
        {"path": str(linked / "caches"), "reason": "reached through a symbolic link"},
        {"path": str(locked), "reason": "cannot be read: permission denied"},
    ]


def test_a_cache_in_use_is_shown_as_such(home, make):
    path = fill(home / ".cache/uv", 10)
    found = scan(make(lambda apps: Usage(frozenset({("uv", str(path / "f0").casefold())}), frozenset(), "")))
    assert [(i["state"], i["reason"]) for i in found["items"]] == [("in use", "in use by uv")]


def test_only_known_categories_can_be_scanned(make):
    for categories in (["dev", "/etc"], ["../.ssh"], [], [["dev"]], "dev", None):
        with pytest.raises(scans.Refusal, match="dev, brew, xcode") as e:
            make().start(categories)
        assert e.value.status == 400


def test_only_macos_15_or_later_is_supported(make):
    for platform in (("linux", ""), ("darwin", "14.7.1"), ("darwin", "")):
        with pytest.raises(scans.Refusal, match="macOS 15") as e:
            make(platform=platform).start(ALL)
        assert e.value.status == 400


def test_an_id_gives_its_item_once(home, make):
    path = fill(home / ".cache/uv", 10)
    s = make()
    item_id = scan(s)["items"][0]["id"]
    assert s.take(item_id).path == path
    assert refused(s, item_id) == 410


def refused(s, item_id):
    with pytest.raises(scans.Refusal) as e:
        s.take(item_id)
    return e.value.status


def test_a_path_or_an_old_id_or_one_from_before_a_restart_gives_nothing(home, make, clock):
    path = fill(home / ".cache/uv", 10)
    s = make()
    first, second = scan(s)["items"][0]["id"], scan(s)["items"][0]["id"]
    assert refused(s, str(path)) == 410
    assert refused(make(), first) == 410  # a new helper knows no ids
    clock.now += 599
    assert s.take(first).path == path
    clock.now += 1
    assert refused(s, second) == 410


def test_one_scan_runs_at_a_time_and_one_nobody_asks_about_stops(home, make, clock):
    fill(home / ".cache/uv", 10)
    entered, go = threading.Event(), threading.Event()

    def snapshot(apps):
        entered.set()
        assert go.wait(30)
        return FREE

    s = make(snapshot)
    scan_id = s.start(ALL)
    assert entered.wait(30)
    assert s.poll(scan_id) == {"done": False, "files": 0, "bytes": 0}
    with pytest.raises(scans.Refusal) as e:
        s.start(ALL)
    assert e.value.status == 409
    clock.now += 5  # the container is gone
    go.set()
    s.join(30)
    with pytest.raises(scans.Refusal) as e:
        s.poll(scan_id)
    assert e.value.status == 410
    assert scan(s)["items"]  # and the next one can start


def test_a_scan_that_breaks_says_so_and_does_not_block_the_next(home, make):
    answers = [ZeroDivisionError("/secret/path"), FREE]

    def snapshot(apps):
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    s = make(snapshot)
    scan_id = s.start(ALL)
    s.join(30)
    with pytest.raises(scans.Refusal) as e:
        s.poll(scan_id)
    assert (e.value.status, e.value.reason) == (500, "the scan failed (ZeroDivisionError)")
    assert scan(s)["items"] == []


def test_a_cache_that_was_not_read_completely_is_not_preselected(home, make):
    part = fill(fill(home / ".cache/uv", 10) / "part", 10)
    part.chmod(0)
    try:
        found = scan(make())
    finally:
        part.chmod(0o700)
    assert [(i["state"], i["reason"]) for i in found["items"]] == [
        ("not selected", "a part of it cannot be read, so it is larger than shown")]
    assert [s["path"] for s in found["skipped"]] == [str(part)]


def test_a_cache_with_another_disk_in_it_is_not_offered(home, make, monkeypatch):
    path = fill(home / ".cache/uv", 10)
    skipped = [{"path": str(path), "reason": "another disk is mounted inside it"}]
    table = Usage(frozenset(), frozenset(), f"/dev/disk9 on {path}/a (apfs)".casefold())
    found = scan(make(lambda apps: table))
    assert (found["items"], found["skipped"]) == ([], skipped)
    monkeypatch.setattr(sizes, "measure", lambda *args: sizes.Measured(mounts=[str(path / "a")]))
    found = scan(make())
    assert (found["items"], found["skipped"]) == ([], skipped)


def test_asking_keeps_a_scan_running(home, make, clock):
    fill(home / ".cache/uv", 10)
    entered, go = threading.Event(), threading.Event()

    def snapshot(apps):
        entered.set()
        assert go.wait(30)
        return FREE

    s = make(snapshot)
    scan_id = s.start(ALL)
    assert entered.wait(30)
    for _ in range(3):
        clock.now += 3
        assert not s.poll(scan_id)["done"]
    go.set()
    s.join(30)
    assert s.poll(scan_id)["done"]
