"""send against live gateways: the upload, its refusals, Ctrl-C and a stalled peer leave nothing queued."""

import hashlib
import threading

import pytest
from hostkit.mesh import jobclient
from hostkit.mesh.jobclient import JobError

from jobdata import make_job, wait_for


def test_send_uploads_only_the_named_file_and_the_job_runs_to_done(rig, tmp_path, monkeypatch):
    # bug: the file arrives altered or not at all, the job is never started, or no record to follow it by (AC2, AC5)
    monkeypatch.setattr(jobclient, "SEND_CHUNK", 7)
    host = rig.host("bee")
    data = b"hello talk, a few chunks long"
    job = make_job(tmp_path, data=data)
    (tmp_path / "work" / "in" / "other.mov").write_bytes(b"not named")
    seen = []
    job_id = jobclient.send(
        rig.store, job, rig.peer("bee"), out_dir=tmp_path / "work" / "out", progress=lambda *a: seen.append(a)
    )
    n = int(job_id.removeprefix("bee-"))
    sent_file = host.js.dir(n) / "out" / "talk.mp4"
    assert hashlib.sha256(sent_file.read_bytes()).hexdigest() == job.files[0].sha256
    assert not list(host.js.dir(n).rglob("other.mov"))
    wait_for(lambda: host.js._load(n)["status"] == "done")
    assert seen[-1][:2] == (len(data), len(data))
    [record] = jobclient.Sent(rig.store).list()
    assert (record.peer_name, record.n, record.out_dir) == ("bee", n, str(tmp_path / "work" / "out"))


def test_a_refused_job_raises_with_the_reason_and_leaves_nothing_on_either_side(rig, tmp_path):
    # bug: the refusal swallowed, or a record kept of a job the peer never took (AC4)
    host = rig.host("bee", installed={})
    with pytest.raises(JobError, match=r"bee refused: missing plugin dev\.dock\.x"):
        jobclient.send(rig.store, make_job(tmp_path), rig.peer("bee"), out_dir=tmp_path)
    assert host.js._numbers() == [] and jobclient.Sent(rig.store).list() == []


def test_cancelling_during_the_upload_removes_the_job_from_the_peer(rig, tmp_path, monkeypatch):
    # bug: Ctrl-C leaves a half-uploaded job holding a queue place (AC13)
    monkeypatch.setattr(jobclient, "SEND_CHUNK", 16)
    host = rig.host("bee")
    stop = threading.Event()
    job = make_job(tmp_path, data=b"x" * 400)
    with pytest.raises(KeyboardInterrupt):
        jobclient.send(
            rig.store,
            job,
            rig.peer("bee"),
            out_dir=tmp_path,
            progress=lambda *_a: stop.set(),
            cancelled=stop.is_set,
        )
    assert host.js._numbers() == [] and jobclient.Sent(rig.store).list() == []


def test_a_peer_that_stops_reading_cuts_the_upload_and_nothing_is_queued(rig, tmp_path, monkeypatch):
    # bug: an upload to a peer that stalls blocks for ever, or leaves its part file and a queued job (AC12)
    from hostkit.mesh.jobs import PutFile

    monkeypatch.setattr(jobclient, "SEND_POLL", 0.1)
    release = threading.Event()
    real = PutFile.write
    monkeypatch.setattr(PutFile, "write", lambda self, data: (release.wait(10), real(self, data))[1])
    host = rig.host("bee")
    job = make_job(tmp_path, data=b"x" * (48 << 20))
    try:
        with pytest.raises(JobError, match="stalled"):
            jobclient.send(rig.store, job, rig.peer("bee"), out_dir=tmp_path, stall=0.5)
        assert host.js._numbers() == [] and jobclient.Sent(rig.store).list() == []
    finally:
        release.set()
