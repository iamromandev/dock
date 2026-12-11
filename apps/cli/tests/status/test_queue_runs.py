"""dock status: the queue and flow runs sections."""

from collections import Counter
from pathlib import Path

from statuskit import make_run, new_store, section, snap
from hostkit.flowruns import Runs
from hostkit.queue import Queue


def test_more_than_five_failed_jobs_show_five_rows_and_a_more_line():
    # catches: no cap on rows, or a wrong remainder count (AC2)
    store = new_store()
    q = Queue(store.home)
    for i in range(7):
        q.update(q.add([f"job{i}"], "/", None, None).id, status="failed", exit=1)
    got = section(snap(store), "queue")
    assert got[0] == "queue: 7 failed"
    assert len(got) == 1 + 5 + 1 and got[-1] == "  … 2 more: dock queue list"
    assert "job6" in got[1]  # newest failed first


def test_queue_header_matches_the_queue_and_a_retry_shows_its_marker():
    # catches: header counts that differ from Queue.jobs, or a retry row without its marker (AC4, NFR3)
    store = new_store()
    q = Queue(store.home)
    first = q.add(["flaky"], "/", None, None, retries=2)
    q.update(first.id, status="failed", exit=1)
    retry, _ = q.retry(first.id, auto=True)
    assert retry is not None
    q.update(q.add(["bu\x1b]0;x\x07sy"], "/", None, None).id, status="running")
    q.update(q.add(["fine"], "/", None, None).id, status="done", exit=0)
    q.update(q.add(["nope"], "/", None, None).id, status="cancelled")
    got = section(snap(store), "queue")
    counts = Counter(j.status for j in q.jobs())
    assert (
        got[0]
        == f"queue: {counts['running']} running, {counts['queued']} queued, {counts['failed']} failed, 1 done, 1 cancelled"
    )
    assert got[0].startswith("queue: 1 running, 1 queued, 1 failed")
    assert any(f"job {retry.id} queued" in r and "(retry 1 of 2 of job 1)" in r for r in got[1:])
    assert not any("fine" in r or "nope" in r for r in got[1:])
    assert "\x1b" not in "".join(got) and "\x07" not in "".join(got) and "bu\ufffd]0;x" in "".join(got)


def test_a_queue_folder_that_cannot_be_read_is_an_error_line_only_there():
    # catches: an unreadable queue taking the whole screen down, or one corrupt job file hiding the others (AC8)
    store = new_store()
    (store.home / "queue").mkdir()
    (store.home / "queue" / "jobs").write_text("not a folder")
    lines = snap(store)
    assert section(lines, "queue")[0].startswith("queue: error: ")
    assert section(lines, "flow runs") == ["flow runs: none"]
    assert section(lines, "machine")[0].startswith("machine: 11.7")
    # one corrupt job file is only skipped: the other jobs still show
    other = new_store()
    q = Queue(other.home)
    q.update(q.add(["good"], "/", None, None).id, status="failed", exit=1)
    (Path(other.home) / "queue" / "jobs" / "000002.json").write_text("{not json")
    got = section(snap(other), "queue")
    assert got[0] == "queue: 1 failed" and "good" in got[1]


def test_flow_runs_show_only_resumable_runs_with_step_and_label():
    # catches: a finished run listed, or the step shown as done instead of the one that broke (AC5)
    store = new_store()
    make_run(store, "20261211T101500Z-3f9a1c2b", "failed", 2, "fi\x1b[31mve.flow.toml")
    make_run(store, "20261210T101500Z-0a1b2c3d", "done", 5)
    got = section(snap(store), "flow runs")
    assert got[0] == "flow runs: 1 resumable"
    assert len(got) == 2 and "20261211T101500Z-3f9a1c2b" in got[1] and "failed at step 3/5" in got[1]
    assert got[1].endswith("fi\ufffd[31mve.flow.toml") and "\x1b" not in "".join(got)
    assert [r.name for r in Runs(store.home).list() if r.status == "failed"] == ["20261211T101500Z-3f9a1c2b"]
