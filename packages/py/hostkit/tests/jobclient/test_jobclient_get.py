"""get_outputs: where files land, writes that fail, disk and rate limits, and when the outputs are worked out."""

import contextlib
import errno
import os
import socket
import stat
import threading
import time
import types

import pytest
from hostkit.mesh import forward, jobclient
from hostkit.mesh.jobclient import JobError
from hostkit.mesh.jobs import JobStore

from jobdata import wait_for
from jobrig import finished, writing_spawn

NESTED = {"sub/dir/x.bin": b"nested bytes"}


def proxy_os(monkeypatch, write):
    """jobclient sees an `os` whose write is `write(real_write, fd, data)`; nothing else in the process changes."""
    real = os
    fake = types.SimpleNamespace()
    fake.__dict__.update({k: getattr(real, k) for k in dir(real) if not k.startswith("__")})
    fake.write = lambda fd, data: write(real.write, fd, data)
    monkeypatch.setattr(jobclient, "os", fake)


def test_a_nested_output_lands_below_the_target_with_folders_made_by_the_umask(rig, tmp_path):
    # bug: nested outputs flattened, or folders created 0700 whatever the umask says
    host = rig.host("bee", spawn=writing_spawn(NESTED))
    job_id, _n, out = finished(rig, tmp_path, host)
    old = os.umask(0o022)
    try:
        got = jobclient.get_outputs(rig.store, job_id)
    finally:
        os.umask(old)
    assert got == [out / "sub" / "dir" / "x.bin"] and got[0].read_bytes() == b"nested bytes"
    assert stat.S_IMODE((out / "sub").stat().st_mode) == 0o755


def test_a_failed_file_removes_the_folders_made_for_it(rig, tmp_path):
    # bug: a damaged nested file leaving empty sub/dir folders behind
    host = rig.host("bee", spawn=writing_spawn(NESTED))
    job_id, n, out = finished(rig, tmp_path, host)
    host.js.outputs(n, rig.me.fingerprint)
    (host.js.dir(n) / "out" / "sub" / "dir" / "x.bin").write_bytes(b"NESTED BYTES")
    with pytest.raises(JobError, match="hash mismatch"):
        jobclient.get_outputs(rig.store, job_id)
    assert list(out.iterdir()) == []


def test_a_link_called_sub_in_the_target_is_never_written_through(rig, tmp_path):
    # bug: output following a planted link out of the folder
    host = rig.host("bee", spawn=writing_spawn(NESTED))
    job_id, _n, out = finished(rig, tmp_path, host)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (out / "sub").symlink_to(elsewhere)
    with pytest.raises(JobError, match="won't write below"):
        jobclient.get_outputs(rig.store, job_id)
    assert list(elsewhere.iterdir()) == []


def test_a_link_named_like_the_output_is_not_written_through(rig, tmp_path):
    # bug: a pre-existing link at the output's name followed, writing a file elsewhere
    host = rig.host("bee")
    job_id, _n, out = finished(rig, tmp_path, host)
    victim = tmp_path / "victim"
    (out / "out.wav").symlink_to(victim)
    assert jobclient.get_outputs(rig.store, job_id) == [out / "out-1.wav"]
    assert not victim.exists() and (out / "out-1.wav").read_bytes() == b"wav bee"


def test_a_short_write_is_finished_and_the_whole_file_is_saved(rig, tmp_path, monkeypatch):
    # bug: os.write's return value ignored, so half of every chunk is lost and the hash (of the bytes received) passes
    host = rig.host("bee", spawn=writing_spawn({"big.bin": os.urandom(100_000)}))
    job_id, _n, out = finished(rig, tmp_path, host)
    proxy_os(monkeypatch, lambda real, fd, data: real(fd, bytes(data)[: max(1, len(data) // 2)]))
    [path] = jobclient.get_outputs(rig.store, job_id)
    assert path.stat().st_size == 100_000


def test_a_full_disk_is_a_local_write_error_not_a_network_one(rig, tmp_path, monkeypatch):
    # bug: "can't talk to bee: No space left on device" for a failure of this machine's disk
    host = rig.host("bee")
    job_id, _n, out = finished(rig, tmp_path, host)

    def full(real, fd, data):
        raise OSError(errno.ENOSPC, "No space left on device")

    proxy_os(monkeypatch, full)
    with pytest.raises(JobError, match="can't write") as e:
        jobclient.get_outputs(rig.store, job_id)
    assert "can't talk" not in str(e.value) and list(out.iterdir()) == []


def test_get_refuses_before_the_first_byte_when_the_disk_has_no_room(rig, tmp_path, monkeypatch):
    # bug: a peer's big output filling this machine's disk
    host = rig.host("bee")
    job_id, _n, out = finished(rig, tmp_path, host)
    monkeypatch.setattr(jobclient, "_free", lambda _folder: jobclient.FREE_RESERVE + 6)  # the file is 7 bytes
    monkeypatch.setattr(jobclient, "_get_one", lambda *a: pytest.fail("a byte was asked for"))
    with pytest.raises(JobError, match=r"not enough free space in .*out"):
        jobclient.get_outputs(rig.store, job_id)


def test_get_refuses_outputs_over_the_size_cap(rig, tmp_path, monkeypatch):
    # bug: no limit on what one job may make this machine download
    host = rig.host("bee")
    job_id, _n, _out = finished(rig, tmp_path, host)
    monkeypatch.setattr(jobclient, "MAX_OUTPUT_BYTES", 6)
    monkeypatch.setattr(jobclient, "_get_one", lambda *a: pytest.fail("a byte was asked for"))
    with pytest.raises(JobError, match="over the limit"):
        jobclient.get_outputs(rig.store, job_id)


def test_a_peer_that_sends_too_slowly_is_cut_and_nothing_is_kept(rig, tmp_path, monkeypatch):
    # bug: a peer dripping a file for ever, holding this machine's connection and a part file
    host = rig.host("bee", spawn=writing_spawn({"big.bin": b"x" * 300_000}))
    job_id, _n, out = finished(rig, tmp_path, host)
    monkeypatch.setattr(jobclient, "MIN_RATE", 10**12)
    monkeypatch.setattr(jobclient, "RATE_GRACE", 0.0)
    with pytest.raises(JobError, match="too slowly"):
        jobclient.get_outputs(rig.store, job_id)
    assert list(out.iterdir()) == []


def test_a_log_that_comes_too_slowly_is_cut(rig, tmp_path, monkeypatch):
    # bug: a log read that a peer can drip for ever
    host = rig.host("bee", spawn=writing_spawn({}, log=b"y" * 300_000))
    job_id, _n, _out = finished(rig, tmp_path, host)
    monkeypatch.setattr(jobclient, "MIN_RATE", 10**12)
    monkeypatch.setattr(jobclient, "RATE_GRACE", 0.0)
    with pytest.raises(JobError, match="too slowly"):
        jobclient.follow_log(rig.store, job_id, lambda _b: None, follow=False)


@pytest.mark.parametrize(("rate", "cut"), [(2000, False), (500, True)], ids=["legal rate", "below the rate"])
def test_a_body_dripping_above_the_minimum_rate_outlives_the_call_deadline_but_a_slower_one_is_cut(
    monkeypatch, rate, cut
):
    # bug: header and body held to the 10 s call deadline, so a 1 MiB body at 80 KiB/s (legal) is cut at 10 s
    monkeypatch.setattr(jobclient, "MIN_RATE", 1000)
    monkeypatch.setattr(jobclient, "RATE_GRACE", 0.3)
    size, piece = 2000, rate // 10
    a, b = socket.socketpair()

    def drip():
        with contextlib.suppress(OSError):  # the reader gave up and closed
            for at in range(0, size, piece):
                time.sleep(0.1)
                a.sendall(b"x" * min(piece, size - at))

    sender = threading.Thread(target=drip, daemon=True)
    sender.start()
    io = forward.Timed(b, time.monotonic() + 0.2)  # the call deadline, far shorter than the transfer
    peer = types.SimpleNamespace(name="bee")
    try:
        if cut:
            with pytest.raises(JobError, match="too slowly"):
                jobclient._read_paced(io, size, peer)
        else:
            assert jobclient._read_paced(io, size, peer) == b"x" * size
    finally:
        a.close()
        b.close()
        sender.join(5)


def slow_hash(monkeypatch, seconds, calls=None):
    real = JobStore._hash_out

    def slow(self, n, parts):
        if calls is not None:
            calls.append(parts)
        time.sleep(seconds)
        return real(self, n, parts)

    monkeypatch.setattr(JobStore, "_hash_out", slow)


def test_the_outputs_are_hashed_when_the_job_finishes_so_the_first_list_is_quick(rig, tmp_path, monkeypatch):
    # bug: the first jouts hashing everything under the client's short deadline
    slow_hash(monkeypatch, 0.8)
    host = rig.host("bee")
    job_id, n, out = finished(rig, tmp_path, host)
    wait_for(lambda: host.js._load(n).get("outs") is not None)
    monkeypatch.setattr(jobclient, "CALL_SECONDS", 0.3)
    assert jobclient.get_outputs(rig.store, job_id) == [out / "out.wav"]


def test_a_list_not_yet_worked_out_is_waited_for_much_longer_than_a_small_call(rig, tmp_path, monkeypatch):
    # bug: the first jouts of an old or recovered job failing at the 10 s client deadline
    host = rig.host("bee")
    job_id, n, out = finished(rig, tmp_path, host)
    host.js._update(n, outs=None)
    slow_hash(monkeypatch, 0.8)
    monkeypatch.setattr(jobclient, "CALL_SECONDS", 0.3)
    assert jobclient.get_outputs(rig.store, job_id) == [out / "out.wav"]


def test_two_calls_at_once_hash_each_output_only_once(rig, tmp_path, monkeypatch):
    # bug: every concurrent jouts hashing all the files again
    host = rig.host("bee")
    _job_id, n, _out = finished(rig, tmp_path, host)
    host.js._update(n, outs=None)
    calls = []
    slow_hash(monkeypatch, 0.3, calls)
    results = []
    threads = [
        threading.Thread(target=lambda: results.append(host.js.outputs(n, rig.me.fingerprint)))
        for _ in range(3)
    ]
    [t.start() for t in threads]
    [t.join(10) for t in threads]
    assert len(calls) == 1 and len(results) == 3 and results[0] == results[1] == results[2]


def test_a_part_name_is_cut_by_bytes_not_characters(rig, tmp_path):
    # bug: 80 three-byte characters making a part file name over the 255 byte limit
    name = "€" * 80 + ".bin"
    host = rig.host("bee", spawn=writing_spawn({name: b"euro"}))
    job_id, _n, out = finished(rig, tmp_path, host)
    assert [p.name for p in jobclient.get_outputs(rig.store, job_id)] == [name]
