"""dock clean, phase 2: finished flow runs and queue jobs (`runs`), log files (`logs`) and `--older-than`. Nothing
running, queued, pending a retry, or written by a live server or the gateway is touched."""

import json
import os
import sys
import time
from pathlib import Path

import pytest
from hostkit.flowruns import Runs
from hostkit.queue import Queue

from src.commands.clean import human

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "clean"))

from cleankit import clean_store, clean_tree, live_entry, run_clean

DAY = 86400.0
OLD_RUN, NEW_RUN, BUSY_RUN, RETRY_RUN = (
    "20200101T000000Z-aaaaaaaa",
    None,  # named now
    "20200102T000000Z-bbbbbbbb",
    "20200103T000000Z-cccccccc",
)


@pytest.fixture
def home(tmp_path):
    """A store with: an old finished flow run, a fresh one, a running one (lock held), a run a queued retry
    resumes; queue jobs old done, fresh failed, queued, running, and a failed one whose retry is queued; logs."""
    store = clean_store(tmp_path)
    runs = Runs(store.home)
    held = []
    for name in (OLD_RUN, NEW_RUN, BUSY_RUN, RETRY_RUN):
        folder, lock = runs.new(name)
        (folder / "work.bin").write_bytes(b"w" * 100)
        if name == BUSY_RUN:
            held.append(lock)
        else:
            lock.release()
    fresh = sorted(n for n in os.listdir(runs.root) if n.endswith(".lock"))[-1][: -len(".lock")]
    q = Queue(store.home)
    now = time.time()

    def job(status, ended=None, **fields):
        j = q.add(["hello"], str(tmp_path), None, None)
        q.log_path(j.id).write_bytes(b"l" * 10)
        return q.update(j.id, status=status, ended=ended, **fields)

    jobs = {
        "old": job("done", now - 30 * DAY),
        "fresh": job("failed", now - 60),
        "queued": job("queued"),
        "running": job("running"),
        "chain": job("failed", now - 30 * DAY, retries=1, run=RETRY_RUN),
    }
    jobs["retry"] = job("queued", retry_of=jobs["chain"].id, attempt=1, retries=1, run=RETRY_RUN)
    logs = store.logs_dir
    for name, age in [
        ("dev.t.a.log", 30 * DAY),
        ("dev.t.b.log", 60),
        ("mesh-gateway.log", 30 * DAY),
        ("mesh-gateway.log.1", 30 * DAY),
        ("dev.t.srv-server.log", 30 * DAY),
    ]:
        (logs / name).write_bytes(b"x" * 20)
        os.utime(logs / name, (now - age, now - age))
    yield store, runs, q, jobs, fresh
    for lock in held:
        lock.release()


def _runs_bytes(q, jobs) -> int:
    """Two finished runs of 100 B each, plus the old and fresh jobs' record and 10 B log."""
    return 200 + sum(q._path(jobs[k].id).stat().st_size + 10 for k in ("old", "fresh"))


def _clean(store, tmp_path, args, **over):
    servers = over.pop("servers", {"dev.t.srv": {"pid": 1}})
    return run_clean(store, tmp_path / "hub", args, live_servers=lambda s: dict(servers), **over)


def test_dry_run_lists_finished_runs_jobs_and_logs_and_keeps_what_is_in_use(home, tmp_path):
    # bug: a running flow run, a queued/running job, a failed attempt whose retry is queued (or the run it resumes),
    # the gateway's log or a live server's log is offered, or --dry-run changes something
    store, runs, q, jobs, fresh = home
    before = clean_tree(store.home)
    code, lines = _clean(store, tmp_path, ["runs", "logs", "--dry-run"])
    assert code == 0
    assert lines[0] == f"runs: 2 flow runs, 2 queue jobs, {human(_runs_bytes(q, jobs))}"
    listed = "\n".join(lines)
    assert f"flow run {OLD_RUN}" in listed and f"flow run {fresh}" in listed
    assert f"job {jobs['old'].id}: hello" in listed and f"job {jobs['fresh'].id}: hello" in listed
    for kept in (
        BUSY_RUN,
        RETRY_RUN,
        f"job {jobs['queued'].id}:",
        f"job {jobs['chain'].id}:",
        "mesh-gateway",
    ):
        assert kept not in listed
    assert "logs: 2 files, 40 B" in lines
    assert "srv-server" not in listed
    assert clean_tree(store.home) == before


def test_yes_deletes_them_and_leaves_everything_in_use(home, tmp_path):
    # bug: deleting goes through the lock of a running run, deletes a pending chain, or the gateway/server logs
    store, runs, q, jobs, fresh = home
    expected = _runs_bytes(q, jobs) + 40
    code, lines = _clean(store, tmp_path, ["runs", "logs", "--yes"])
    assert code == 0
    assert lines[-1] == f"freed {human(expected)}"
    assert not runs.work(OLD_RUN).exists() and not runs.work(fresh).exists()
    assert runs.work(BUSY_RUN).is_dir() and runs.work(RETRY_RUN).is_dir()
    assert {j.id for j in q.jobs()} == {jobs[k].id for k in ("queued", "running", "chain", "retry")}
    assert sorted(os.listdir(store.logs_dir)) == [
        "dev.t.srv-server.log",
        "mesh-gateway.log",
        "mesh-gateway.log.1",
    ]


def test_older_than_keeps_what_changed_since_and_leaves_weights_and_leftovers_alone(home, tmp_path):
    # bug: --older-than is ignored (fresh runs, jobs or logs go), measured from the wrong time, or applied to images
    store, runs, q, jobs, fresh = home
    (store.data_root / "dev.t.gone").mkdir()
    code, lines = _clean(
        store, tmp_path, ["--older-than", "7d", "--yes"], servers={}
    )  # a live server skips weights
    assert code == 0
    assert runs.work(fresh).is_dir() and not runs.work(OLD_RUN).exists()
    assert jobs["fresh"].id in {j.id for j in q.jobs()} and jobs["old"].id not in {j.id for j in q.jobs()}
    assert (store.logs_dir / "dev.t.b.log").exists() and not (store.logs_dir / "dev.t.a.log").exists()
    assert not (store.data_root / "dev.t.gone").exists()


def test_a_log_link_is_removed_as_a_link_and_its_target_kept(home, tmp_path):
    # bug: a link in logs/ is followed and the user's file deleted (or its size counted)
    store, *_ = home
    mine = tmp_path / "mine.txt"
    mine.write_text("keep")
    (store.logs_dir / "link.log").symlink_to(mine)
    code, lines = _clean(store, tmp_path, ["logs", "--yes"])
    assert code == 0 and not os.path.lexists(store.logs_dir / "link.log")
    assert mine.read_text() == "keep"


def test_a_damaged_servers_json_skips_logs(home, tmp_path):
    # bug: a damaged servers.json reads as "no servers", so a live server's open log is deleted
    store, *_ = home
    (store.home / "servers.json").write_text("{nope")
    before = sorted(os.listdir(store.logs_dir))
    code, lines = run_clean(store, tmp_path / "hub", ["logs", "--yes"], live_servers=None)
    assert code == 1
    assert lines[0].startswith("logs: skipped: cannot read servers.json: ")
    assert sorted(os.listdir(store.logs_dir)) == before


def test_a_live_servers_log_is_kept_by_the_real_registry(home, tmp_path):
    # bug: the logs kind is not wired to the real servers.json, so the running server's log is deleted
    store, *_ = home
    (store.home / "servers.json").write_text(json.dumps({"dev.t.a": live_entry()}))
    code, lines = run_clean(store, tmp_path / "hub", ["logs", "--yes"], live_servers=None)
    assert code == 0
    assert (store.logs_dir / "dev.t.a.log").exists() and not (store.logs_dir / "dev.t.b.log").exists()


def test_what_changes_while_the_prompt_waits_is_checked_again_and_nothing_is_added(home, tmp_path):
    # bug: a job restarted, a server started or a run claimed meanwhile is deleted, or the re-check adds a log that
    # was not shown
    store, runs, q, jobs, fresh = home
    servers = {"dev.t.srv": {"pid": 1}}
    held = []

    def answer(question):
        q.update(jobs["old"].id, status="running")
        servers["dev.t.a"] = {"pid": 1}
        held.append(runs.claim(OLD_RUN))
        (store.logs_dir / "late.log").write_text("new")
        return "y"

    try:
        code, lines = _clean(store, tmp_path, ["runs", "logs"], ask=answer, servers=servers)
    finally:
        for lock in held:
            lock.release()
    assert jobs["old"].id in {j.id for j in q.jobs()}
    assert runs.work(OLD_RUN).is_dir()
    assert (store.logs_dir / "dev.t.a.log").exists() and (store.logs_dir / "late.log").exists()
    assert not (store.logs_dir / "dev.t.b.log").exists() and not runs.work(fresh).exists()


def test_an_unreadable_job_file_skips_the_runs_kind(home, tmp_path):
    # bug: a job of a newer dock ("paused") is skipped by the reader, so the run only it references is deleted as a
    # free flow run
    store, runs, q, jobs, fresh = home
    (q.jobs_dir / "00000099.json").write_text(
        json.dumps({"id": 99, "args": ["x"], "cwd": "/", "in_dir": None, "out_dir": None, "status": "paused"})
    )
    code, lines = _clean(store, tmp_path, ["runs", "--yes"])
    assert code == 1
    assert lines[0].startswith("runs: skipped: cannot read queue job 00000099.json: ")
    assert runs.work(OLD_RUN).is_dir() and runs.work(fresh).is_dir()


def test_three_hundred_jobs_go_in_one_queue_step_listed_by_lowest_id(tmp_path, monkeypatch):
    # bug: each job item re-reads and rewrites the whole queue (quadratic), or the ten shown are not the lowest ids
    store = clean_store(tmp_path)
    q = Queue(store.home)
    for _ in range(300):
        j = q.add(["hello"], str(tmp_path), None, None)
        q.update(j.id, status="done", ended=1.0)
    calls = []
    real = Queue.remove_finished
    monkeypatch.setattr(
        Queue, "remove_finished", lambda self, *a, **kw: calls.append(1) or real(self, *a, **kw)
    )
    code, lines = _clean(store, tmp_path, ["runs", "--dry-run"])
    assert [ln.split(":")[0].strip() for ln in lines[1:11]] == [f"job {i}" for i in range(1, 11)]
    code, lines = _clean(store, tmp_path, ["runs", "--yes"])
    assert code == 0 and len(calls) == 1 and q.jobs() == []


def test_a_job_that_starts_again_just_before_the_delete_is_no_longer_finished(home, tmp_path, monkeypatch):
    # bug: the delete trusts the listing, so a job restarted between the re-check and the delete goes
    store, runs, q, jobs, fresh = home
    real = Queue.remove_finished

    def restart_first(self, only, before=None):
        self.update(jobs["old"].id, status="running")
        return real(self, only, before)

    monkeypatch.setattr(Queue, "remove_finished", restart_first)
    code, lines = _clean(store, tmp_path, ["runs", "--yes"])
    assert code == 1
    assert f"job {jobs['old'].id}: hello: no longer finished" in lines[-2]
    assert jobs["old"].id in {j.id for j in q.jobs()}


def test_a_jobs_run_that_is_busy_is_not_counted_as_freed(tmp_path):
    # bug: a job's run being resumed (locked) is reported as freed although it stays
    store = clean_store(tmp_path)
    runs, q = Runs(store.home), Queue(store.home)
    folder, lock = runs.new(OLD_RUN)
    (folder / "big.bin").write_bytes(b"b" * 5000)
    j = q.add(["hello"], str(tmp_path), None, None)
    q.update(j.id, status="done", ended=1.0, run=OLD_RUN)
    try:
        code, lines = _clean(store, tmp_path, ["runs", "--yes"])
    finally:
        lock.release()
    assert code == 1
    assert f"its run {OLD_RUN} is busy" in lines[-2]
    assert folder.is_dir() and q.jobs() == []


def test_older_than_uses_a_runs_record_time_for_the_run_and_its_job(tmp_path):
    # bug: a run's age is taken from its name stamp, so a run (or a job whose run) changed today goes with --older-than
    store = clean_store(tmp_path)
    runs, q = Runs(store.home), Queue(store.home)
    for name in (OLD_RUN, BUSY_RUN):
        runs.new(name)[1].release()
        runs.record_path(name).write_text("{}")  # fresh mtime, old name stamp
    j = q.add(["hello"], str(tmp_path), None, None)
    q.update(j.id, status="done", ended=1.0, run=BUSY_RUN)
    code, lines = _clean(store, tmp_path, ["runs", "--older-than", "7d", "--dry-run"])
    assert (code, lines) == (0, ["nothing to clean"])


def test_the_log_of_a_server_that_is_starting_is_kept(home, tmp_path):
    # bug: only servers.json is read, so the log a starting server (holding servers/<id>.lock) writes is deleted
    import fcntl

    store, *_ = home
    (store.home / "servers").mkdir()
    fd = os.open(store.home / "servers" / "dev.t.a.lock", os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX)
    try:
        code, lines = _clean(store, tmp_path, ["logs", "--yes"])
    finally:
        os.close(fd)
    assert code == 0 and (store.logs_dir / "dev.t.a.log").exists()
    assert not (store.logs_dir / "dev.t.b.log").exists()


def test_folders_in_logs_are_neither_listed_nor_deleted(home, tmp_path):
    # bug: a folder in logs/ (a plugin's own log tree) is listed and removed with everything in it
    store, *_ = home
    (store.logs_dir / "sub").mkdir()
    (store.logs_dir / "sub" / "keep.log").write_text("k")
    code, lines = _clean(store, tmp_path, ["logs", "--yes"])
    assert code == 0 and not any("sub" in ln for ln in lines)
    assert (store.logs_dir / "sub" / "keep.log").read_text() == "k"


@pytest.mark.parametrize("folder", ["logs", "data"])
@pytest.mark.parametrize("when", ["before listing", "after listing"])
def test_a_logs_or_data_folder_that_is_a_link_is_never_cleaned_through(home, tmp_path, folder, when):
    # bug: logs/ or data/ is (or becomes, while the prompt waits) a link, and files elsewhere are deleted through it
    store, *_ = home
    real = store.logs_dir if folder == "logs" else store.data_root
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    victim = elsewhere / ("dev.t.b.log" if folder == "logs" else "dev.t.gone")
    if folder == "logs":
        victim.write_text("mine")
    else:
        (real / "dev.t.gone").mkdir()
        victim.mkdir()
        (victim / "keep.txt").write_text("mine")

    def swap():
        real.rename(tmp_path / f"old-{folder}")
        real.symlink_to(elsewhere)

    if when == "before listing":
        swap()
    kind = "logs" if folder == "logs" else "leftovers"
    ask = (lambda q: swap() or "y") if when == "after listing" else (lambda q: "y")
    code, lines = _clean(store, tmp_path, [kind], ask=ask, interactive=True)
    assert code == 1
    if when == "before listing":
        assert any(f"{folder}/ is a link" in ln for ln in lines)
    assert sorted(p.name for p in elsewhere.iterdir()) == [victim.name]
    assert (victim if folder == "logs" else victim / "keep.txt").read_text() == "mine"
