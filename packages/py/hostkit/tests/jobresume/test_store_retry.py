"""The peer's job store: retry, the run fields of a record, and deleting a job's flow run with the job."""

import json
import threading

import pytest
from hostkit import flow
from hostkit.flow import Flow, Step
from hostkit.flowruns import RunError, new_name
from hostkit.mesh import jobs
from hostkit.mesh.jobs import JobRefused, JobStore

from jobdata import INSTALLED, OTHER, OWNER, entry, queue_job, request

FLOW_TEXT = flow.to_toml(Flow({}, (Step("p.a", "one"),)))


def new_job(js, kind="flow", owner=OWNER):
    over = (
        {"kind": "flow", "args": [], "flow": FLOW_TEXT, "grants": [], "has_in": False}
        if kind == "flow"
        else {}
    )
    n = js.create(owner, request([], **over))
    js.start(n, owner)
    return n


def failed_job(js, kind="flow", run=None, owner=OWNER, how="failed"):
    """A job that ran and ended `how` (failed or cancelled), with `run` as the flow run it kept."""
    n = new_job(js, kind, owner)
    assert js.claim_next()["n"] == n
    js.append_log(n, "first attempt\n")
    if how == "failed":
        js.finish(n, 1, "exit 1")
    else:
        js.cancel(n, owner)
        js.finish(n, None, "stopped")
    if run is not None:
        js._update(n, run=run)
    return n


def log(js, n):
    return (js.dir(n) / "log").read_text()


@pytest.mark.parametrize(
    "kind, run, fresh, mode",
    [
        ("flow", True, False, "resume"),
        ("flow", True, True, "fresh"),
        ("flow", False, False, "fresh"),  # a job of an older dock, or one that never started its flow
        ("command", False, False, "command"),
    ],
)
def test_retry_queues_the_same_job_again_and_says_how_it_will_run(jobstore, kind, run, fresh, mode):
    # bug: retry makes another job number, keeps the old exit and error, marks a fresh retry or a command job as
    # a resume, or forgets the separator that shows where the new attempt starts in the log
    name = new_name() if run else None
    n = failed_job(jobstore, kind, name)
    before = jobstore._load(n)
    assert jobstore.retry(n, OWNER, fresh) == mode
    rec = jobstore.get(n, OWNER)
    assert (rec["status"], rec["started"], rec["ended"], rec["exit"], rec["error"]) == (
        "queued",
        None,
        None,
        None,
        None,
    )
    assert (rec["pid"], rec["lstart"], rec["cancel"], rec["outs"], rec["retries"]) == (
        None,
        None,
        False,
        None,
        1,
    )
    assert (rec["resume"], rec["run"], rec["baseline"], rec["files"]) == (
        mode == "resume", name, before["baseline"], before["files"],
    )  # fmt: skip
    assert log(jobstore, n) == f"first attempt\n== retry ({mode})\n"
    assert [r["n"] for r in jobstore._all()] == [n]


@pytest.mark.parametrize(
    "case", ["running", "done", "queued", "other sender", "no such number", "folder gone"]
)
def test_retry_refuses_what_is_not_a_finished_job_of_the_caller(jobstore, case):
    # bug: another sender can retry (or learn about) a job, a live or successful job is rerun, or a job whose
    # folder was deleted is queued
    n = failed_job(jobstore)
    asked, who = n, OWNER
    if case == "running":
        jobstore._update(n, status="running")
    elif case == "done":
        jobstore._update(n, status="done")
    elif case == "queued":
        jobstore._update(n, status="queued")
    elif case == "other sender":
        who = OTHER
    elif case == "no such number":
        asked = 999
    else:
        import shutil

        shutil.rmtree(jobstore.dir(n))
    with pytest.raises(JobRefused) as got:
        jobstore.retry(asked, who, False)
    if case in ("other sender", "no such number", "folder gone"):
        assert str(got.value) == "no such job"  # a sender never learns that someone else's job exists
        with pytest.raises(JobRefused) as unknown:
            jobstore.retry(999, who, False)
        assert str(unknown.value) == str(got.value)
    else:
        assert str(got.value) == f"job is {case}"


@pytest.mark.parametrize("limit", ["per sender", "total"])
def test_retry_keeps_the_queue_limits(jobstore, monkeypatch, limit):
    # bug: retry is a way around the 20 queued jobs per sender and 100 in all that a new job is held to
    n = failed_job(jobstore)
    new_job(jobstore)  # one more of the same sender waits in the queue
    monkeypatch.setattr(jobs, "MAX_QUEUED_PER_SENDER" if limit == "per sender" else "MAX_QUEUED", 1)
    with pytest.raises(JobRefused, match="queue full"):
        jobstore.retry(n, OWNER, False)
    assert jobstore._load(n)["status"] == "failed"
    monkeypatch.setattr(jobs, "MAX_QUEUED_PER_SENDER", 2)
    monkeypatch.setattr(jobs, "MAX_QUEUED", 2)
    assert jobstore.retry(n, OWNER, False) == "fresh"


def test_a_cancelled_upload_cannot_be_retried_because_its_files_never_arrived(jobstore):
    # bug: a job cancelled before it started is queued with input files that were never uploaded
    n = jobstore.create(OWNER, request([{"root": "in", "rel": "talk.mp4", "size": 3, "sha256": "0" * 64}]))
    jobstore.cancel(n, OWNER)
    with pytest.raises(JobRefused, match="missing files"):
        jobstore.retry(n, OWNER, False)


def test_outputs_after_a_retry_include_the_files_the_first_attempt_wrote(jobstore):
    # bug: the outputs are kept from the failed attempt (the retry's files are never offered), or are worked out
    # again from nothing so the first attempt's finished steps are lost (AC9)
    n = failed_job(jobstore, run=new_name())
    (jobstore.dir(n) / "out" / "step1.txt").write_bytes(b"one")
    assert [o["rel"] for o in jobstore.outputs(n, OWNER)] == ["step1.txt"]
    jobstore.retry(n, OWNER, False)
    assert jobstore._load(n)["outs"] is None
    assert jobstore.claim_next()["n"] == n
    (jobstore.dir(n) / "out" / "step2.txt").write_bytes(b"two")
    jobstore.finish(n, 0, None)
    outs = jobstore.outputs(n, OWNER)
    assert {o["rel"]: o["size"] for o in outs} == {"step1.txt": 3, "step2.txt": 3}


def test_record_fields_of_other_versions_are_tolerated_and_kept(jobstore):
    # bug: a job file from before this change, with a hostile run name, or with a field a newer dock added makes the
    # job vanish from its owner; or a retry drops the newer field (rollback and upgrade both lose data)
    n = failed_job(jobstore)
    path = jobstore.dir(n) / "job.json"
    raw = json.loads(path.read_text())
    for k in ("run", "resume", "retries"):
        raw.pop(k, None)
    raw["future"] = {"a": 1}
    path.write_text(json.dumps(raw))
    assert jobstore.get(n, OWNER)["status"] == "failed"
    assert jobstore.retry(n, OWNER, False) == "fresh"
    assert jobstore._load(n)["future"] == {"a": 1}
    jobstore.claim_next()
    jobstore.finish(n, 1, "x")
    for bad in ("../../etc", "", 5, ["x"], "20260101T000000Z-ZZZZZZZZ"):
        jobstore._update(n, run=bad, resume=True, retries="many")
        rec = jobstore.get(n, OWNER)
        assert (rec["run"], rec["resume"], rec["retries"]) == (None, False, 0)
        assert jobstore.retry(n, OWNER, False) == "fresh"
        jobstore.claim_next()
        jobstore.finish(n, 1, "x")


def test_set_run_stores_the_name_and_drops_the_run_it_replaces(tmp_path):
    # bug: a job that starts over leaves its old run on disk for good, deletes the run it just named, or is told it
    # was saved when the job is gone
    gone = []
    js = JobStore(tmp_path / "jobs", installed=lambda: dict(INSTALLED), forget_run=gone.append)
    old, name = new_name(), new_name()
    n = failed_job(js, run=old)
    js.set_run(n, name)
    rec = js._load(n)
    assert rec is not None and (rec["run"], rec["resume"], gone) == (name, False, [old])
    js.set_run(n, name)
    assert gone == [old]  # the same name again deletes nothing
    for bad in ("../x", None):
        with pytest.raises(RunError):
            js.set_run(n, bad)
    with pytest.raises(OSError):
        js.set_run(999, name)


def test_a_removed_or_swept_job_takes_its_run_with_it_outside_the_lock_and_never_raises(tmp_path, clock):
    # bug: runs of deleted jobs pile up in the flows folder, a failing delete breaks `jobs rm` or the hourly sweep,
    # or the (slow) delete of a deep folder holds the store lock so every other job operation waits
    seen = []
    js = None

    def forget(name):
        free = []

        def probe():
            free.append(js._lock.acquire(timeout=2))
            js._lock.release()

        thread = threading.Thread(target=probe)
        thread.start()
        thread.join()
        seen.append((name, free == [True]))
        if len(seen) == 1:
            raise RuntimeError("cannot delete")

    js = JobStore(tmp_path / "jobs", installed=lambda: dict(INSTALLED), clock=clock, forget_run=forget)
    a, b, c = new_name(), new_name(), new_name()
    first, second = failed_job(js, run=a), failed_job(js, run=b)
    js.remove(first, OWNER)  # forget raises: the removal still happens
    assert not js.dir(first).exists() and seen == [(a, True)]
    clock.now += jobs.KEEP_SECONDS + 10
    assert js.sweep() == 1 and seen[1] == (b, True) and not js.dir(second).exists()
    third = failed_job(js, run=c)
    js.remove(third, OWNER)
    assert [s[0] for s in seen] == [a, b, c]
    plain = queue_job(js)
    jobstore_n = js.cancel(plain, OWNER)
    assert jobstore_n == "cancelled"
    js.remove(plain, OWNER)  # a job with no run: nothing to forget
    assert len(seen) == 3


def test_outputs_hashed_while_a_retry_lands_are_not_stored_for_the_next_attempt(jobstore, monkeypatch):
    # bug: a hash that began before the retry finishes after it and saves the old list, so after the rerun the job
    # offers only the first attempt's files
    n = failed_job(jobstore, run=new_name())
    (jobstore.dir(n) / "out" / "one.txt").write_bytes(b"1")
    inside, go = threading.Event(), threading.Event()
    real = jobstore._hash_out

    def gated(num, parts):
        inside.set()
        go.wait(5)
        return real(num, parts)

    monkeypatch.setattr(jobstore, "_hash_out", gated)
    worker = threading.Thread(target=jobstore.warm_outputs, args=(n,))
    worker.start()
    assert inside.wait(5)
    assert jobstore.retry(n, OWNER, False) == "resume"
    go.set()
    worker.join(5)
    assert jobstore._load(n)["outs"] is None  # the stale list was not kept
    monkeypatch.undo()
    jobstore.claim_next()
    (jobstore.dir(n) / "out" / "two.txt").write_bytes(b"2")
    jobstore.finish(n, 0, None)
    assert sorted(o["rel"] for o in jobstore.outputs(n, OWNER)) == ["one.txt", "two.txt"]


def test_retry_of_a_cancelled_upload_does_not_offer_the_uploaded_inputs_as_outputs(jobstore):
    # bug: a job cancelled before it ever started has an empty baseline, so an input uploaded into out/ comes back as
    # an output of the retried job
    data = b"input"
    n = jobstore.create(OWNER, request([entry("seed.bin", data, root="out")], has_in=False))
    jobstore.put(n, OWNER, 0, [data])
    jobstore.cancel(n, OWNER)
    assert jobstore.retry(n, OWNER, False) == "command"
    jobstore.claim_next()
    (jobstore.dir(n) / "out" / "result.txt").write_bytes(b"r")
    jobstore.finish(n, 0, None)
    assert [o["rel"] for o in jobstore.outputs(n, OWNER)] == ["result.txt"]


def test_a_job_cancelled_while_running_is_retried_with_its_cancel_flag_cleared(jobstore):
    # bug: the old cancel request stays set, so the rerun ends as cancelled even when it succeeds
    n = failed_job(jobstore, how="cancelled")
    assert jobstore._load(n)["cancel"] is True and jobstore._load(n)["status"] == "cancelled"
    jobstore.retry(n, OWNER, False)
    assert jobstore._load(n)["cancel"] is False
    jobstore.claim_next()
    jobstore.finish(n, 0, None)
    assert jobstore._load(n)["status"] == "done"
