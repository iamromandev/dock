"""check_peer, choose_peer (who runs the job) and the sent.json records."""

import socket
import stat
import time

import pytest
from hostkit.mesh import forward, jobclient, jobops
from hostkit.mesh.jobclient import JobError

from jobdata import PLUGIN, make_job

NO_INFO = dict.fromkeys(
    ("gpu_kind", "gpu_name", "gpu_mb", "mem_total", "mem_avail", "cpus", "os", "arch", "dock"), None
)


def info(gpu=None, mem=None):
    return forward.Info(**{**NO_INFO, "gpu_kind": gpu, "mem_avail": mem}, servers={})


IDLE = ({"ok": True, "queued": 0, "running": False}, None)
BUSY = ({"ok": True, "queued": 1, "running": True}, None)


@pytest.mark.parametrize(
    ("case", "reason"),
    [
        ("ok", None),
        ("off", "doesn't accept jobs"),
        ("old", "doesn't support jobs"),
        ("plugin", "missing plugin dev.dock.nope"),
        ("down", "unreachable"),
    ],
)
def test_check_peer_says_why_a_machine_would_not_run_the_job(rig, tmp_path, monkeypatch, case, reason):
    # bug: "unknown op" or "not shared" shown as a failure of the job, an unreachable machine hanging (AC1, AC11)
    host = rig.host("b", jobs=case != "off")
    if case == "old":
        monkeypatch.setattr(jobops, "OPS", frozenset())
    peer = rig.peer("b")
    if case == "down":
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            peer.port = s.getsockname()[1]  # closed again
    job = make_job(tmp_path, needs=[("dev.dock.nope", "1.0")] if case == "plugin" else None)
    reply, why = jobclient.check_peer(rig.me, peer, job, time.monotonic() + 3)
    assert why == reason
    assert (reply is not None) == (reason is None)
    assert host.js._numbers() == []  # a check creates nothing


def test_the_idle_machine_with_the_plugin_wins_and_the_others_say_why_not(rig, tmp_path):
    # bug: a busy machine chosen over an idle one, or one lacking the plugin tried at all (AC4)
    for name in "bcdef":
        rig.pair(name, 1, rig.make_machine(f"x{name}")[1])
    answers = {
        "b": IDLE,
        "c": BUSY,
        "d": (None, f"missing plugin {PLUGIN}"),
        "e": IDLE,
        "f": (None, "doesn't support jobs"),
    }
    infos = {"b": info("none"), "c": info("cuda"), "d": info("cuda"), "e": info("cuda"), "f": None}
    peer, notes = jobclient.choose_peer(
        rig.store,
        make_job(tmp_path),
        check=lambda me, p, job, deadline: answers[p.name],
        info=lambda me, p: (infos[p.name], [], 0.01),
    )
    assert peer.name == "e"  # load first, then the better GPU
    assert sorted(notes) == [f"d: missing plugin {PLUGIN}", "f doesn't support jobs"]


@pytest.mark.parametrize(
    ("on", "text"),
    [
        ("d", f"d: missing plugin {PLUGIN}"),
        ("nope", "nope is not paired"),
        (None, "f doesn't support jobs"),
    ],
)
def test_no_candidate_is_an_error_that_names_every_machine_ruled_out(rig, tmp_path, on, text):
    # bug: --on a machine lacking the plugin quietly runs elsewhere; a job falling back to this machine (AC4)
    for name in "df":
        rig.pair(name, 1, rig.make_machine(f"x{name}")[1])
    answers = {"d": (None, f"missing plugin {PLUGIN}"), "f": (None, "doesn't support jobs")}
    with pytest.raises(JobError, match=text):
        jobclient.choose_peer(
            rig.store,
            make_job(tmp_path),
            on=on,
            check=lambda me, p, job, deadline: answers[p.name],
            info=lambda me, p: (None, [], 0.01),
        )


def test_machines_that_never_answer_do_not_hold_the_choice_up(rig, tmp_path, monkeypatch):
    # bug: probes in a row, so two hung machines cost 2 x the timeout (AC13)
    monkeypatch.setattr(jobclient, "PROBE_SECONDS", 0.6)
    rig.host("good")
    hung = []  # listening, never accepting: the connection opens, the handshake gets no answer
    for i in range(2):
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen()
        hung.append(srv)
        rig.pair(f"hung{i}", srv.getsockname()[1], rig.make_machine(f"h{i}")[1])
    started = time.monotonic()
    try:
        peer, notes = jobclient.choose_peer(rig.store, make_job(tmp_path))
    finally:
        for s in hung:
            s.close()
    assert peer.name == "good"
    assert time.monotonic() - started < 2.0
    assert len(notes) == 2


def test_sent_records_are_kept_in_a_private_file_and_found_by_their_id(rig):
    # bug: sent.json readable by others or half-written; two jobs with one number on different machines mixed up
    sent = jobclient.Sent(rig.store)
    sent.add(jobclient.Record("fp1", "bee", 3, "dub", "/o", 1.0, None))
    sent.add(jobclient.Record("fp2", "cee", 3, "dub2", "/o2", 2.0, None))
    sent.update([("fp1", 3, {"status": "done"})])
    assert [(r.peer_name, r.n, r.last) for r in sent.list()] == [
        ("bee", 3, {"status": "done"}),
        ("cee", 3, None),
    ]
    assert stat.S_IMODE(sent.path.stat().st_mode) == 0o600
    assert not list(sent.path.parent.glob("*.tmp"))
    assert jobclient.parse_id("cee-3") == ("cee", 3)
    assert jobclient.parse_id("a-b-12") == ("a-b", 12)
    sent.remove("fp1", 3)
    assert [r.peer_name for r in sent.list()] == ["cee"]


@pytest.mark.parametrize(
    "text", ["3", "bee", "bee-", "bee-0", "bee-x", "bee-3.5", "-3", "bee-+3", "bee- 3", "bee-" + "9" * 5000]
)
def test_only_machine_dash_number_is_a_job_id(text):
    # bug: "3" or "bee-0" accepted and then looked up as something else
    with pytest.raises(JobError, match="is not a job id"):
        jobclient.parse_id(text)
