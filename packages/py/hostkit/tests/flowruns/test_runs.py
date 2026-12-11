"""Runs: the lock, listing and removal."""

import calendar
import fcntl
import os
import resource
import stat
import threading

import pytest
from hostkit import flow
from hostkit.flow import Flow, Step
from hostkit.flowruns import RunError

FLOW = Flow({}, (Step("p.a", "one"), Step("p.b", "two"), Step("p.c", "three")))


def make(runs, name, status=None, steps=0, folder=True):
    """A run called `name`: its folder (unless `folder` is False) and, when `status` is set, its record."""
    if folder:
        runs.work(name).mkdir(parents=True)
    if status is not None:
        runs.root.mkdir(parents=True, exist_ok=True)
        runs.begin(
            name, label=f"label {name[-2:]}", kind="run", flow_text=flow.to_toml(FLOW), params={}, in_dir=None,
            out_dir=str(runs.root), in_source="current folder", out_source="current folder",
            start_dir=str(runs.root), keep=False,
        )  # fmt: skip
        for n in range(1, steps + 1):
            runs.step_done(name, n, {})
        if status != "running":
            runs.finish(name, status, steps + 1 if status != "done" else None, None)


def by_name(runs):
    return {x.name: x for x in runs.list()}


@pytest.mark.parametrize("case", ["claim", "new with the lock file unlinked first"])
def test_claim_is_exclusive_until_released(runs, monkeypatch, case):
    # bug: two processes can both own a run; or a new run locks a file another process unlinked in between, so
    # nothing on disk shows it as held
    if case != "claim":
        real, calls = fcntl.flock, []

        def flock(fd, op):
            if not calls:  # a `remove` or `forget` of another process lands between the create and the flock
                calls.append(fd)
                for stale in runs.root.glob("*.lock"):
                    stale.unlink()
            real(fd, op)

        monkeypatch.setattr(fcntl, "flock", flock)
        work, lock = runs.new()
        assert [p.name for p in runs.root.glob("*.lock")] == [f"{work.name}.lock"]
        assert runs.claim(work.name) is None  # held for real
        lock.release()
        return
    name = "20260101T000000Z-aaaaaaaa"
    make(runs, name)
    first = runs.claim(name)
    assert first is not None
    assert runs.claim(name) is None
    first.release()
    again = runs.claim(name)
    assert again is not None
    again.release()


def test_claim_of_an_unknown_run_creates_nothing(runs):
    # bug: claim leaves a lock file for a run that never existed
    with pytest.raises(RunError, match="no such run"):
        runs.claim("20260101T000000Z-aaaaaaaa")
    assert not runs.root.exists() or list(runs.root.iterdir()) == []


def test_claim_waits_out_a_brief_probe(runs):
    # bug: a claim that lands while `list` probes the lock reports "running" and fails
    name = "20260101T000000Z-aaaaaaaa"
    make(runs, name)
    runs.claim(name).release()
    fd = os.open(runs.lock_path(name), os.O_RDWR)
    fcntl.flock(fd, fcntl.LOCK_EX)
    timer = threading.Timer(0.02, lambda: os.close(fd))
    timer.start()
    try:
        lock = runs.claim(name)
    finally:
        timer.join()
    assert lock is not None
    lock.release()


def test_a_lock_that_cannot_be_opened_lists_as_unreadable(runs):
    # bug: an odd lock path makes the whole listing raise
    name = "20260101T000000Z-aaaaaaaa"
    make(runs, name, "failed")
    runs.lock_path(name).mkdir()
    assert by_name(runs)[name].status == "unreadable"


@pytest.mark.parametrize("kind", ["temp", "lock", "held lock"])
def test_a_lone_temp_or_lock_file_is_listed_and_removed_by_name(run, kind):
    # bug: a crashed write or a stray `<name>.lock` is never listed, so `rm --all` leaves it for good; or removing it
    # creates a lock file, deletes a held one, or takes a neighbour's files
    other = "20260101T000000Z-bbbbbbbb"
    root = run.runs.root
    mine = root / f"{run.name}.run.json.abcd1234.tmp"
    mine.write_text("{")
    leftover = root / (f"{other}.run.json.abcd1234.tmp" if kind == "temp" else f"{other}.lock")
    leftover.write_text("{")
    (root / f"{other}.run.json.abcd1234.tmp.x").write_text("{")  # not a temp file of a run
    fd = None
    if kind == "held lock":
        fd = os.open(leftover, os.O_RDWR)
        fcntl.flock(fd, fcntl.LOCK_EX)
    try:
        got = {x.name: x for x in run.runs.list()}
        assert set(got) == {run.name, other}
        assert got[other].status == ("running" if fd is not None else "no record")
        assert got[other].has_folder is False
        run.runs.remove(run.name)
        assert not mine.exists() and leftover.exists()
        if fd is not None:
            with pytest.raises(RunError, match="is running"):
                run.runs.remove(other)
            assert leftover.exists()
            return
        before = {p.name for p in root.iterdir()}
        run.runs.remove(other)
        assert not leftover.exists()
        assert {p.name for p in root.iterdir()} == before - {leftover.name}  # nothing created
    finally:
        if fd is not None:
            os.close(fd)


def test_statuses(runs):
    # bug: a status is derived from the record alone, ignoring the lock, or a bare folder crashes the listing
    failed, interrupted, running, running_bare, done, bare, bad = (
        f"20260101T00000{i}Z-aaaaaaa{i}" for i in range(7)
    )
    make(runs, failed, "failed", steps=2)
    make(runs, interrupted, "running", steps=1)
    make(runs, running, "running", steps=1)
    make(runs, running_bare)
    make(runs, done, "done", steps=3)
    make(runs, bare)
    make(runs, bad, "failed")
    runs.record_path(bad).write_text("{")
    runs.claim(interrupted).release()  # a crashed run leaves a lock file nobody holds
    runs.claim(failed).release()
    held = [runs.claim(running), runs.claim(running_bare)]
    try:
        got = by_name(runs)
    finally:
        for lock in held:
            lock.release()
    assert {n: x.status for n, x in got.items()} == {
        failed: "failed", interrupted: "interrupted", running: "running", running_bare: "running",
        done: "done", bare: "no record", bad: "unreadable",
    }  # fmt: skip
    assert (got[failed].done, got[failed].total, got[failed].label) == (2, 3, f"label {failed[-2:]}")
    assert (got[bare].done, got[bare].total, got[bare].label) == (None, None, None)
    assert got[bare].created == calendar.timegm((2026, 1, 1, 0, 0, 5))
    assert not runs.lock_path(bare).exists()  # listing never creates a lock file


def test_a_record_without_its_folder_is_listed(runs):
    # bug: a run whose folder is gone vanishes from the list, so it cannot be cleaned up; or a failed unlink of its
    # record escapes as a raw OSError
    name = "20260101T000000Z-aaaaaaaa"
    make(runs, name, "failed", folder=False)
    assert runs.list()[0].name == name and runs.list()[0].has_folder is False
    if os.geteuid() == 0:
        return  # root ignores the folder mode, so the failed unlink cannot be provoked this way
    runs.root.chmod(0o500)
    try:
        with pytest.raises(RunError, match="cannot delete"):
            runs.forget(name)
    finally:
        runs.root.chmod(0o700)
    assert runs.record_path(name).exists()


def test_other_names_and_symlinked_folders_are_ignored_and_newest_is_first(runs, tmp_path):
    # bug: a stray folder or a link is listed (and so could be removed), or the order is oldest first
    old, new = "20250101T000000Z-aaaaaaaa", "20260101T000000Z-bbbbbbbb"
    make(runs, old)
    make(runs, new)
    for stray in ("notes", "20260101T000000Z-zzzzzzzz", "20260101T000000Z-aaaaaaaa.tmp"):
        (runs.root / stray).mkdir()
    (runs.root / "random.run.json").write_text("{}")
    target = tmp_path / "elsewhere"
    target.mkdir()
    (runs.root / "20270101T000000Z-cccccccc").symlink_to(target)
    assert [x.name for x in runs.list()] == [new, old]


def test_remove_deletes_folder_record_and_lock(run):
    # bug: one of the three is left behind
    (run.work / "sub").mkdir()
    (run.work / "sub" / "f").write_text("x")
    run.runs.claim(run.name).release()
    run.runs.remove(run.name)
    assert not run.work.exists()
    assert not run.runs.record_path(run.name).exists() and not run.runs.lock_path(run.name).exists()
    assert run.runs.list() == []


def test_remove_refuses_a_running_run(run):
    # bug: a run that is still going loses its folder
    lock = run.runs.claim(run.name)
    try:
        with pytest.raises(RunError, match="is running"):
            run.runs.remove(run.name)
    finally:
        lock.release()
    assert run.work.exists() and run.runs.record_path(run.name).exists()


def test_remove_refuses_a_symlinked_folder_and_keeps_its_target(runs, tmp_path):
    # bug: rmtree follows a planted link and deletes someone else's folder
    name = "20260101T000000Z-aaaaaaaa"
    target = tmp_path / "precious"
    target.mkdir()
    (target / "keep").write_text("x")
    runs.root.mkdir(parents=True)
    runs.work(name).symlink_to(target)
    with pytest.raises(RunError):
        runs.remove(name)
    assert (target / "keep").read_text() == "x" and runs.work(name).is_symlink()
    assert not runs.lock_path(name).exists()  # a refusal leaves no lock file


def test_remove_deletes_read_only_files_and_folders(run, monkeypatch):
    # bug: a read-only output (a plugin may create one) stops the removal
    ro = run.work / "ro"
    ro.mkdir()
    (ro / "f").write_text("x")
    os.chmod(ro / "f", 0o400)
    os.chmod(ro, 0o500)
    # no way to change a folder mode without following links: refuse and keep the folder
    with monkeypatch.context() as m:
        m.setattr(os, "supports_follow_symlinks", set())
        m.delattr(os, "O_PATH", raising=False)
        with pytest.raises(RunError, match="cannot change folder modes safely"):
            run.runs.remove(run.name)
    assert run.work.exists()
    run.runs.remove(run.name)
    assert not run.work.exists()


@pytest.mark.parametrize("case", ["path_max", "fd_limit", "fd_limit_stuck"])
def test_remove_deletes_a_tree_deeper_than_path_max(run, monkeypatch, case):
    # bug: a path-based pre-walk stops at PATH_MAX (4096 bytes on Linux), or one fd per level runs out of descriptors
    name, levels = ("d" * 255, 20) if case == "path_max" else ("d", 400)
    fd = os.open(run.work, os.O_RDONLY)
    for _ in range(levels):
        os.mkdir(name, dir_fd=fd)
        nxt = os.open(name, os.O_RDONLY, dir_fd=fd)
        os.close(fd)
        fd = nxt
    os.mkdir("ro", 0o700, dir_fd=fd)
    ro = os.open("ro", os.O_RDONLY, dir_fd=fd)
    with os.fdopen(os.open("f", os.O_WRONLY | os.O_CREAT, 0o600, dir_fd=ro), "w") as f:
        f.write("x")
    os.fchmod(ro, 0o500)
    os.close(ro)
    os.close(fd)
    if case == "path_max":
        run.runs.remove(run.name)
        assert not run.work.exists()
        return
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    real_setrlimit = resource.setrlimit
    resource.setrlimit(resource.RLIMIT_NOFILE, (256, hard))
    try:
        if case == "fd_limit":
            run.runs.remove(run.name)
            assert not run.work.exists()
            assert resource.getrlimit(resource.RLIMIT_NOFILE)[0] == 256  # restored
        else:  # the limit cannot be raised: the user is told how to delete it
            monkeypatch.setattr(resource, "setrlimit", lambda *_a: (_ for _ in ()).throw(ValueError("no")))
            with pytest.raises(
                RunError, match=rf"Too many open files; delete it by hand: rm -rf .*{run.name}"
            ):
                run.runs.remove(run.name)
            assert run.work.exists()
    finally:
        real_setrlimit(resource.RLIMIT_NOFILE, (soft, hard))


def test_remove_never_chmods_through_a_symlink(run, tmp_path):
    # bug: the pre-walk makes the target of a planted link writable
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep").write_text("x")
    os.chmod(outside, 0o500)
    (run.work / "link").symlink_to(outside)
    try:
        run.runs.remove(run.name)
        assert stat.S_IMODE(outside.stat().st_mode) == 0o500
        assert (outside / "keep").read_text() == "x"
    finally:
        os.chmod(outside, 0o700)
