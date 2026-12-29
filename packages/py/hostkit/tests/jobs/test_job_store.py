"""The peer-side job store: settings, path checks, limits, ownership, uploads, outputs, retention, recovery."""

import errno
import os
import stat
import subprocess
import sys
import time

import pytest
from hostkit.mesh import jobs
from hostkit.mesh.jobs import JobRefused, check_rel
from hostkit.mesh.share import ShareSettings
from hostkit.mesh.wire import MeshError

from jobdata import ARG0, COMMAND, INSTALLED, OTHER, OWNER, PLUGIN, entry, install_plugin, request, sha

DATA = b"hello talk"


def queued(js, owner=OWNER, name="talk.mp4", data=DATA, **over):
    """A job with one uploaded input, started."""
    n = js.create(owner, request([entry(name, data)], **over))
    js.put(n, owner, 0, [data])
    js.start(n, owner)
    return n


# settings ----------------------------------------------------------------------------------------------------------
def test_jobs_sharing_is_off_by_default_private_and_independent_of_weights(store):
    # bug: default on, set_weights wiping the jobs key (or the reverse), a world-readable file
    s = ShareSettings(store)
    assert s.jobs() is False
    s.set_jobs(True)
    s.set_weights(True)
    s.set_weights(False)
    fresh = ShareSettings(store)
    assert fresh.jobs() is True and fresh.weights() is False
    assert stat.S_IMODE(fresh.path.stat().st_mode) == 0o600
    fresh.set_jobs(False)
    fresh.set_weights(True)
    assert ShareSettings(store).jobs() is False and ShareSettings(store).weights() is True


def test_a_damaged_jobs_setting_is_an_error_not_off(store):
    # bug: a non-boolean read as "on"
    s = ShareSettings(store)
    s.set_jobs(False)
    s.path.write_text('{"jobs": "yes"}')
    with pytest.raises(MeshError, match=r"share\.json"):
        s.jobs()


# paths -------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    "rel",
    [
        "",
        "/etc/x",
        "../x",
        "a/../b",
        "a//b",
        "a/./b",
        "a\\b",
        "a\0b",
        "x" * 257,
        "a/",
        ".",
        "..",
        "bad\nname",
        "\ud800",
    ],
)
def test_check_rel_refuses_anything_that_could_leave_the_job_folder(rel):
    # bug: an absolute, parent, empty, backslash, NUL, control, over-long or unencodable name accepted
    with pytest.raises(JobRefused):
        check_rel(rel)


def test_check_rel_gives_the_segments_of_a_relative_posix_name():
    assert check_rel("frames/0001.png") == ("frames", "0001.png")


# create and limits -------------------------------------------------------------------------------------------------
def test_create_numbers_jobs_up_and_never_reuses_a_removed_number_and_keeps_everything_private(jobstore):
    # bug: reused ids (a stale sender record pointing at someone else's job), loose modes
    a = jobstore.create(OWNER, request())
    jobstore.cancel(a, OWNER)
    jobstore.remove(a, OWNER)
    b = jobstore.create(OWNER, request())
    assert (a, b) == (1, 2)
    d = jobstore.root / str(b)
    assert stat.S_IMODE(d.stat().st_mode) == 0o700 and stat.S_IMODE((d / "in").stat().st_mode) == 0o700
    assert stat.S_IMODE((d / "job.json").stat().st_mode) == 0o600
    rec = jobstore.get(b, OWNER)
    assert rec["owner"] == OWNER and rec["status"] == "uploading"


def mut(**over):
    return over


@pytest.mark.parametrize(
    "change, error",
    [
        (
            mut(needs=[["dev.dock.gone", "1.0"]], args=["dev.dock.gone:x", "x"]),
            "missing plugin dev.dock.gone",
        ),
        (mut(needs=[[PLUGIN, "2.0"]]), f"plugin {PLUGIN} is 1.0 here"),
        (mut(args=["--in", "/etc"]), "bad request"),
        (mut(args=["login", "x"]), "bad request"),  # a dock command that is not one of the plugins it needs
        (mut(args=[ARG0, {"file": 3}]), "bad request"),
        (mut(args=[PLUGIN, "run"]), "bad request"),  # a bare id is not a name dock can run
        (mut(args=[f"{PLUGIN}:", "run"]), "bad request"),
        (mut(args=[f"{PLUGIN}:../x", "run"]), "bad request"),
        (mut(args=[f"dev.dock.other:{COMMAND}", "run"]), "bad request"),  # a plugin it does not need
        (mut(kind="flow", flow=None, args=[]), "bad request"),
        (mut(kind="other"), "bad request"),
        (mut(kind="flow", flow="[x]", args=[], grants=["x"] * 2000), "bad request"),
        (mut(needs=[[PLUGIN, "1.0"]] * 100), "bad request"),
    ],
)
def test_create_refuses_a_request_that_could_run_something_else_or_is_malformed(jobstore, change, error):
    # bug: a sender choosing the dock command (flow --yes, --in /etc), a needs list not checked against what is installed
    with pytest.raises(JobRefused, match=error):
        jobstore.create(OWNER, request(**change))
    assert not any(p.name.isdigit() for p in jobstore.root.iterdir())


def test_create_refuses_over_the_size_and_file_limits_and_duplicate_names(jobstore, monkeypatch):
    # bug: a 2 GB input accepted (disk filled), too many files, one name twice
    big = entry("a.bin", b"x")
    big["size"] = jobs.MAX_INPUT_BYTES + 1
    with pytest.raises(JobRefused, match="too big"):
        jobstore.create(OWNER, request([big]))
    monkeypatch.setattr(jobs, "MAX_FILES", 2)
    many = [entry(f"f{i}", b"x") for i in range(3)]
    with pytest.raises(JobRefused, match="too many files"):
        jobstore.create(OWNER, request(many))
    with pytest.raises(JobRefused, match="bad request"):
        jobstore.create(OWNER, request([entry("a", b"x"), entry("a", b"y")]))
    with pytest.raises(JobRefused, match="bad path"):
        jobstore.create(OWNER, request([entry("../a", b"x")]))


def test_the_queue_is_capped_per_sender_and_in_total_and_a_finished_job_frees_its_place(
    jobstore, monkeypatch
):
    # bug: one sender filling the whole queue, a limit that counts finished jobs
    monkeypatch.setattr(jobs, "MAX_QUEUED_PER_SENDER", 2)
    monkeypatch.setattr(jobs, "MAX_QUEUED", 3)
    first = jobstore.create(OWNER, request())
    jobstore.create(OWNER, request())
    with pytest.raises(JobRefused, match="queue full"):
        jobstore.create(OWNER, request())
    jobstore.create(OTHER, request())
    with pytest.raises(JobRefused, match="queue full"):
        jobstore.create(OTHER, request())  # three in total
    jobstore.cancel(first, OWNER)
    jobstore.create(OWNER, request())


def test_precheck_counts_what_is_waiting_and_running_and_applies_the_same_limits(jobstore):
    # bug: jcheck answering ok for a job jsubmit would refuse
    n = queued(jobstore)
    assert jobstore.precheck(OWNER, [[PLUGIN, "1.0"]], 10, 1) == (1, False)
    jobstore.claim_next()
    assert jobstore.precheck(OWNER, [[PLUGIN, "1.0"]], 10, 1) == (0, True)
    with pytest.raises(JobRefused, match="too big"):
        jobstore.precheck(OWNER, [[PLUGIN, "1.0"]], jobs.MAX_INPUT_BYTES + 1, 1)
    with pytest.raises(JobRefused, match="missing plugin"):
        jobstore.precheck(OWNER, [["dev.dock.gone", "1"]], 1, 1)
    assert n == 1


def test_the_first_word_a_job_keeps_is_one_dock_resolves_to_the_plugin_that_was_needed(store, tmp_path):
    # bug: args[0] a bare plugin id, which `dock` cannot run, so every real job is refused or fails
    install_plugin(store)
    js = jobs.JobStore(
        tmp_path / "jobs", installed=lambda: {m: e["version"] for m, e in store.index().items()}
    )
    n = js.create(OWNER, request())
    job = js.get(n, OWNER)
    assert job is not None
    manifest, command = store.resolve(job["args"][0])
    assert (manifest.id, command) == (PLUGIN, COMMAND)


def test_stale_uploads_stop_counting_against_the_queue_without_waiting_for_the_sweep(jobstore, clock):
    # bug: 20 aborted uploads locking a sender out for up to an hour (until the hourly sweep)
    for _ in range(jobs.MAX_QUEUED_PER_SENDER):
        jobstore.create(OWNER, request())
    with pytest.raises(JobRefused, match="queue full"):
        jobstore.create(OWNER, request())
    clock.now += jobs.UPLOAD_STALE + 1
    assert jobstore.create(OWNER, request()) > jobs.MAX_QUEUED_PER_SENDER
    assert len([p for p in jobstore.root.iterdir() if p.name.isdigit()]) == 1


def test_a_sender_keeps_at_most_its_byte_cap_of_finished_jobs_the_oldest_are_deleted(jobstore, monkeypatch):
    # bug: finished jobs of one sender filling the disk for seven days; another sender's jobs deleted
    blob = b"z" * 10_000
    old = [queued(jobstore, name=f"f{i}", data=blob) for i in range(3)]
    other = queued(jobstore, owner=OTHER, name="o", data=blob)
    for _ in range(4):
        n = jobstore.claim_next()["n"]
        jobstore.finish(n, 0, None)
    monkeypatch.setattr(jobs, "MAX_KEPT_BYTES_PER_SENDER", 3 * jobstore.usage(old[0]))
    jobstore.create(OWNER, request([entry("n", blob)]))
    present = {p.name for p in jobstore.root.iterdir() if p.name.isdigit()}
    assert str(old[0]) not in present and {str(old[1]), str(old[2]), str(other)} <= present


def test_a_job_is_refused_when_the_disk_would_be_left_under_the_reserve(tmp_path, clock):
    # bug: a 2 GB upload filling the disk of the machine that runs the plugins
    free = [5_000]
    js = jobs.JobStore(
        tmp_path / "jobs", installed=lambda: dict(INSTALLED), clock=clock, free=lambda: free[0], reserve=1_000
    )
    big = entry("a", b"x" * 4_500)
    with pytest.raises(JobRefused, match="not enough disk space"):
        js.precheck(OWNER, [[PLUGIN, "1.0"]], 4_500, 1)
    with pytest.raises(JobRefused, match="not enough disk space"):
        js.create(OWNER, request([big]))
    n = js.create(OWNER, request([entry("a", b"x" * 3_000)]))
    free[0] = 2_000  # the disk filled up meanwhile
    with pytest.raises(JobRefused, match="not enough disk space"):
        js.open_put(n, OWNER, 0)


# uploads -----------------------------------------------------------------------------------------------------------
def test_put_writes_a_verified_file_under_its_folder_with_private_mode_and_leaves_no_part_file(jobstore):
    # bug: bytes written before the hash is checked, wrong place, a part file left behind
    files = [entry("frames/0001.png", b"png"), entry("out-note.txt", b"note", root="out")]
    n = jobstore.create(OWNER, request(files))
    jobstore.put(n, OWNER, 0, [b"p", b"ng"])
    jobstore.put(n, OWNER, 1, [b"note"])
    d = jobstore.root / str(n)
    assert (d / "in/frames/0001.png").read_bytes() == b"png" and (
        d / "out/out-note.txt"
    ).read_bytes() == b"note"
    assert stat.S_IMODE((d / "in/frames/0001.png").stat().st_mode) == 0o600
    assert not [p for p in d.iterdir() if p.name.startswith(".part")]


@pytest.mark.parametrize(
    "chunks, error",
    [([b"HELLO TALK"], "hash mismatch"), ([DATA, b"!"], "too big"), ([b"hello"], "size mismatch")],
)
def test_put_refuses_wrong_content_or_size_and_leaves_nothing(jobstore, chunks, error):
    # bug: a file that is not what the manifest said kept; a size not exact; a part file left
    n = jobstore.create(OWNER, request([entry("talk.mp4", DATA)]))
    with pytest.raises(JobRefused, match=error):
        jobstore.put(n, OWNER, 0, chunks)
    d = jobstore.root / str(n)
    assert not (d / "in/talk.mp4").exists()
    assert not [p for p in d.iterdir() if p.name.startswith(".part")]


def test_put_will_not_write_through_a_link_in_the_job_folder(jobstore, tmp_path):
    # bug: a folder that is a symlink to elsewhere followed by an upload (write outside the job)
    n = jobstore.create(OWNER, request([entry("sub/x.bin", b"abc")]))
    outside = tmp_path / "outside"
    outside.mkdir()
    os.symlink(outside, jobstore.root / str(n) / "in" / "sub")
    with pytest.raises(JobRefused):
        jobstore.put(n, OWNER, 0, [b"abc"])
    assert list(outside.iterdir()) == []
    link = jobstore.root / str(n) / "in" / "x.bin"
    n2 = jobstore.create(OWNER, request([entry("x.bin", b"abc")]))
    os.symlink(outside / "victim", jobstore.root / str(n2) / "in" / "x.bin")
    jobstore.put(n2, OWNER, 0, [b"abc"])  # the name is replaced, never written through
    assert not (outside / "victim").exists() and not link.exists()
    assert (jobstore.root / str(n2) / "in" / "x.bin").read_bytes() == b"abc"
    assert not (jobstore.root / str(n2) / "in" / "x.bin").is_symlink()


def test_a_second_upload_of_the_same_file_at_once_is_refused(jobstore):
    # bug: two writers of one file mixing their bytes
    n = jobstore.create(OWNER, request([entry("a", b"abc")]))
    first = jobstore.open_put(n, OWNER, 0)
    try:
        with pytest.raises(JobRefused, match="busy"):
            jobstore.open_put(n, OWNER, 0)
    finally:
        first.abort()
    jobstore.put(n, OWNER, 0, [b"abc"])


def test_start_needs_every_file_and_then_queues_the_job_with_a_baseline_of_out(jobstore):
    # bug: a job queued with missing input; the out folder's own files reported later as outputs
    n = jobstore.create(OWNER, request([entry("a", b"1"), entry("keep.txt", b"k", root="out")]))
    jobstore.put(n, OWNER, 0, [b"1"])
    with pytest.raises(JobRefused, match="missing files"):
        jobstore.start(n, OWNER)
    assert jobstore.get(n, OWNER)["status"] == "uploading"
    jobstore.put(n, OWNER, 1, [b"k"])
    jobstore.start(n, OWNER)
    rec = jobstore.get(n, OWNER)
    assert rec["status"] == "queued" and list(rec["baseline"]) == ["keep.txt"]


# ownership ---------------------------------------------------------------------------------------------------------
def test_every_operation_treats_another_senders_job_as_not_existing(jobstore):
    # bug: a job reachable by number from another peer
    n = queued(jobstore)
    other = OTHER
    assert jobstore.get(n, other) is None and jobstore.list(other) == []
    for call in (
        lambda: jobstore.put(n, other, 0, [DATA]),
        lambda: jobstore.start(n, other),
        lambda: jobstore.cancel(n, other),
        lambda: jobstore.remove(n, other),
        lambda: jobstore.outputs(n, other),
        lambda: jobstore.log_path(n, other),
    ):
        with pytest.raises(JobRefused, match="no such job"):
            call()
    assert jobstore.get(n, OWNER)["status"] == "queued"


def test_list_gives_only_the_callers_jobs_newest_first(jobstore):
    # bug: another sender's jobs listed, oldest first
    a, b = jobstore.create(OWNER, request()), jobstore.create(OWNER, request())
    jobstore.create(OTHER, request())
    assert [j["n"] for j in jobstore.list(OWNER)] == [b, a]
    assert set(jobstore.list(OWNER)[0]) >= {
        "n",
        "label",
        "status",
        "created",
        "started",
        "ended",
        "exit",
        "error",
    }


# running -----------------------------------------------------------------------------------------------------------
def test_claim_next_takes_the_oldest_queued_job_and_marks_it_running(jobstore, clock):
    # bug: newest first, a claimed job claimed twice, a job still uploading claimed
    jobstore.create(OWNER, request())  # uploading: never claimed
    a, b = queued(jobstore), queued(jobstore, name="b.mp4")
    first = jobstore.claim_next()
    assert first["n"] == a and first["status"] == "running" and first["started"] == clock.now
    assert jobstore.claim_next()["n"] == b
    assert jobstore.claim_next() is None


def test_finish_records_done_failed_and_cancelled(jobstore):
    # bug: exit codes mapped to the wrong status; a cancel request lost when the process ends
    ok, bad, stopped = queued(jobstore), queued(jobstore, name="b"), queued(jobstore, name="c")
    for _ in range(3):
        jobstore.claim_next()
    jobstore.finish(ok, 0, None)
    jobstore.finish(bad, 3, None)
    assert jobstore.cancel(stopped, OWNER) == "running"
    jobstore.finish(stopped, -15, None)
    got = {n: jobstore.get(n, OWNER) for n in (ok, bad, stopped)}
    assert (got[ok]["status"], got[ok]["exit"]) == ("done", 0)
    assert (got[bad]["status"], got[bad]["exit"], got[bad]["error"]) == ("failed", 3, "exit 3")
    assert got[stopped]["status"] == "cancelled" and got[stopped]["ended"] is not None


def test_cancel_stops_a_queued_job_before_it_starts(jobstore):
    # bug: a cancelled job still claimed
    n = queued(jobstore)
    assert jobstore.cancel(n, OWNER) == "cancelled"
    assert jobstore.claim_next() is None


def test_remove_deletes_the_folder_but_not_while_running(jobstore):
    # bug: removing a running job's files under it
    n = queued(jobstore)
    jobstore.claim_next()
    with pytest.raises(JobRefused, match="running"):
        jobstore.remove(n, OWNER)
    jobstore.finish(n, 0, None)
    jobstore.remove(n, OWNER)
    assert not (jobstore.root / str(n)).exists() and jobstore.get(n, OWNER) is None


# outputs -----------------------------------------------------------------------------------------------------------
def test_outputs_are_the_regular_files_that_are_new_or_changed_under_out_only(jobstore, tmp_path):
    # bug: sent files returned as outputs, symlinks followed, outputs of an unfinished job
    files = [entry("sent.txt", b"s", root="out"), entry("talk.mp4", DATA)]
    n = jobstore.create(OWNER, request(files))
    jobstore.put(n, OWNER, 0, [b"s"])
    jobstore.put(n, OWNER, 1, [DATA])
    jobstore.start(n, OWNER)
    jobstore.claim_next()
    with pytest.raises(JobRefused, match="not finished"):
        jobstore.outputs(n, OWNER)
    out = jobstore.root / str(n) / "out"
    (out / "new").mkdir()
    (out / "new/result.wav").write_bytes(b"wav")
    (out / "sent.txt").write_bytes(b"changed")
    os.symlink(tmp_path, out / "link")
    os.symlink(out / "new/result.wav", out / "alias.wav")
    jobstore.finish(n, 0, None)
    got = jobstore.outputs(n, OWNER)
    assert got == [
        {"rel": "new/result.wav", "size": 3, "sha256": sha(b"wav")},
        {"rel": "sent.txt", "size": 7, "sha256": sha(b"changed")},
    ]
    assert jobstore.outputs(n, OWNER) == got


def test_outputs_stop_hashing_at_the_cap_and_hash_without_holding_the_store_lock(jobstore, monkeypatch):
    # bug: every one of 100000 files hashed before the cap is applied; a big hash blocking every other job op
    n = queued(jobstore)
    jobstore.claim_next()
    for i in range(5):
        (jobstore.dir(n) / "out" / f"f{i}").write_bytes(b"x")
    jobstore.finish(n, 0, None)
    monkeypatch.setattr(jobs, "MAX_OUTPUTS", 2)
    calls, held = [], []
    real = jobstore._hash_out

    def spy(num, parts):
        calls.append(parts)
        held.append(jobstore._lock._is_owned())
        return real(num, parts)

    monkeypatch.setattr(jobstore, "_hash_out", spy)
    assert len(jobstore.outputs(n, OWNER)) == 2
    assert len(calls) == 2 and held == [False, False]


@pytest.mark.parametrize(
    ("code", "kept"),
    [
        (errno.EMFILE, False),
        (errno.ENFILE, False),
        (errno.EIO, False),
        (errno.EINTR, False),
        (errno.ENOENT, True),
    ],
)
def test_only_a_permanent_error_marks_a_file_as_not_an_output_for_good(jobstore, monkeypatch, code, kept):
    # bug: one EMFILE while hashing cached the job as having no outputs for ever (its results never downloadable)
    n = queued(jobstore)
    jobstore.claim_next()
    (jobstore.dir(n) / "out" / "f").write_bytes(b"x")
    jobstore.finish(n, 0, None)
    real, calls = jobstore._hash_out, []

    def flaky(num, parts):
        calls.append(parts)
        if len(calls) == 1:
            raise OSError(code, os.strerror(code))
        return real(num, parts)

    monkeypatch.setattr(jobstore, "_hash_out", flaky)
    if kept:
        assert jobstore.outputs(n, OWNER) == [] and jobstore.outputs(n, OWNER) == []
        assert len(calls) == 1
        return
    with pytest.raises(JobRefused):
        jobstore.outputs(n, OWNER)
    assert jobstore.get(n, OWNER)["outs"] is None
    assert jobstore.outputs(n, OWNER) == [{"rel": "f", "size": 1, "sha256": sha(b"x")}]


def test_a_job_removed_while_its_outputs_are_hashed_is_gone_for_good(jobstore, monkeypatch):
    # bug: the hashing finishing after a delete recreating the record or folder, or answering for a deleted job
    n = queued(jobstore)
    jobstore.claim_next()
    (jobstore.dir(n) / "out" / "f").write_bytes(b"x")
    jobstore.finish(n, 0, None)
    real = jobstore._hash_out

    def hash_then_remove(num, parts):
        got = real(num, parts)
        jobstore.remove(n, OWNER)  # the sender deletes the job while the hashing is still going
        return got

    monkeypatch.setattr(jobstore, "_hash_out", hash_then_remove)
    with pytest.raises(JobRefused, match="no such job"):
        jobstore.outputs(n, OWNER)
    assert not (jobstore.root / str(n)).exists() and jobstore.get(n, OWNER) is None
    assert jobstore._load(n) is None


# retention and recovery --------------------------------------------------------------------------------------------
def test_sweep_deletes_finished_jobs_after_seven_days_and_stale_uploads_only(jobstore, clock):
    # bug: a running or queued job swept; finished jobs kept for ever; a live upload swept
    done, young, wait, run = (
        queued(jobstore),
        queued(jobstore, name="b"),
        queued(jobstore, name="c"),
        queued(jobstore, name="d"),
    )
    stale, active = jobstore.create(OWNER, request()), jobstore.create(OWNER, request([entry("a", b"1")]))
    jobstore.claim_next()
    jobstore.finish(done, 0, None)
    clock.now += jobs.KEEP_SECONDS - 10
    jobstore.claim_next()
    jobstore.finish(young, 0, None)
    jobstore.claim_next()  # `wait` runs
    put = jobstore.open_put(active, OWNER, 0)  # an upload in progress is never stale
    clock.now += 20
    jobstore.sweep()
    present = {p.name for p in jobstore.root.iterdir() if p.name.isdigit()}
    assert str(done) not in present
    assert str(young) in present and str(wait) in present and str(run) in present and str(active) in present
    clock.now += jobs.UPLOAD_STALE + 1
    jobstore.sweep()
    assert str(stale) not in {p.name for p in jobstore.root.iterdir()}
    assert str(active) in {p.name for p in jobstore.root.iterdir()}
    put.abort()


def test_recover_fails_a_running_job_as_interrupted_and_keeps_queued_ones(jobstore):
    # bug: a crashed run left "running" for ever, or a queued job lost
    run, wait = queued(jobstore), queued(jobstore, name="b")
    jobstore.claim_next()
    assert jobstore.recover() == [run]
    rec = jobstore.get(run, OWNER)
    assert (rec["status"], rec["error"]) == ("failed", "interrupted")
    assert jobstore.get(wait, OWNER)["status"] == "queued"


@pytest.mark.parametrize("matching", [True, False])
def test_recover_stops_a_leftover_child_only_when_its_start_time_matches(jobstore, matching, monkeypatch):
    # bug: a reused pid killed (another program), or a real leftover child left running
    from hostkit import pidstart

    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
    try:
        n = queued(jobstore)
        jobstore.claim_next()
        jobstore.set_pid(n, child.pid, pidstart.fingerprint(child.pid) if matching else "not its start time")
        monkeypatch.setattr(jobs, "STOP_AFTER", 1.0)
        jobstore.recover()
        deadline = time.monotonic() + 5
        while matching and child.poll() is None and time.monotonic() < deadline:
            time.sleep(0.05)
        assert (child.poll() is not None) is matching
    finally:
        child.kill()
        child.wait()


@pytest.mark.parametrize("fails", ["at once", "after one answer", "after SIGTERM"])
def test_a_leftover_child_that_cannot_be_checked_is_recovered_later(jobstore, monkeypatch, tmp_path, fails):
    # bug: `ps` fails once, so the job ends as interrupted while its child runs on with nothing left to stop it: at
    # the first look, at the second one just before SIGTERM, or before the SIGKILL of a child that ignores SIGTERM
    from hostkit import pidstart

    asked = tmp_path / "asked"  # made by the child when SIGTERM reaches it
    code = (
        "import pathlib, signal, sys, time\n"
        "signal.signal(signal.SIGTERM, lambda *_: pathlib.Path(sys.argv[1]).touch())\n"
        "print('ready', flush=True)\n"
        "while True: time.sleep(60)\n"
    )
    child = subprocess.Popen(
        [sys.executable, "-c", code, str(asked)], start_new_session=True, stdout=subprocess.PIPE, text=True
    )
    real, answers = pidstart.fingerprint, []

    def fingerprint(pid):
        if asked.exists() if fails == "after SIGTERM" else len(answers) >= (fails == "after one answer"):
            return None
        answers.append(real(pid))
        return answers[-1]

    try:
        assert child.stdout.readline() == "ready\n"
        n = queued(jobstore)
        jobstore.claim_next()
        jobstore.set_pid(n, child.pid, pidstart.fingerprint(child.pid))
        monkeypatch.setattr(jobs, "STOP_AFTER", 1.0)
        said = []
        runner = jobs.JobRunner(jobstore, "dock", emit=said.append)
        with monkeypatch.context() as m:
            m.setattr(pidstart, "fingerprint", fingerprint)
            runner._recover()
            runner._recover()
        assert asked.exists() == (fails == "after SIGTERM")
        assert jobstore.get(n, OWNER)["status"] == "running" and child.poll() is None
        assert not runner._recovered  # the loop tries again
        assert len(said) == 1 and "could not be checked" in said[0]
        runner._recover()  # `ps` answers again
        assert runner._recovered and jobstore.get(n, OWNER)["error"] == "interrupted"
        assert child.wait(timeout=5) is not None
    finally:
        child.kill()
        child.wait()
        child.stdout.close()


def test_a_job_record_that_is_damaged_is_skipped_not_fatal(jobstore):
    # bug: one broken job.json stopping list and claim for everybody
    n = queued(jobstore)
    broken = jobstore.create(OWNER, request())
    (jobstore.root / str(broken) / "job.json").write_text("{not json")
    assert [j["n"] for j in jobstore.list(OWNER)] == [n]
    assert jobstore.claim_next()["n"] == n
    assert jobstore.create(OWNER, request()) > broken
