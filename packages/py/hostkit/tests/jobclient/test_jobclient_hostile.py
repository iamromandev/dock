"""What a peer says is never trusted: hostile or broken answers to jouts, jlist, jlog and jcheck."""

import json
import time

import pytest
from hostkit.mesh import jobclient
from hostkit.mesh.jobclient import JobError, Record, Sent

from jobdata import make_job
from jobrig import finished, speak

SHA = "ab" * 32


def listing(*files) -> bytes:
    return json.dumps({"files": list(files)}).encode()


def one(**over) -> dict:
    return {"rel": "out.wav", "size": 3, "sha256": SHA, **over}


@pytest.mark.parametrize(
    "body",
    [
        listing(one(rel="../x")),
        listing(one(rel="/etc/x")),
        listing(one(rel="a/../b")),
        listing(one(rel="a\\b")),
        listing(one(rel="a\x1bb")),
        listing(one(sha256="zz" * 32)),
        listing(one(sha256="ab")),
        listing(one(size=-1)),
        listing(one(size=True)),
        listing(*[one(rel=f"f{i}") for i in range(1001)]),
        b"[" * 100_000,
        b"\xff\xfe not utf-8",
        b'{"files": 5}',
    ],
    ids=[
        "dotdot",
        "absolute",
        "inner dotdot",
        "backslash",
        "escape",
        "bad hash",
        "short hash",
        "negative size",
        "bool size",
        "1001 files",
        "deep nesting",
        "not utf-8",
        "not a list",
    ],
)
def test_a_hostile_list_of_outputs_is_refused_and_nothing_is_written(rig, tmp_path, monkeypatch, body):
    # bug: a peer-chosen name written outside the folder, or a malformed list crashing instead of a JobError
    host = rig.host("bee")
    job_id, _n, out = finished(rig, tmp_path, host)
    speak(monkeypatch, "jouts", {"ok": True, "size": len(body)}, body)
    with pytest.raises(JobError, match="can't be used"):
        jobclient.get_outputs(rig.store, job_id)
    assert list(out.iterdir()) == [] and list(tmp_path.rglob("*.part")) == []


@pytest.mark.parametrize(
    ("value", "kept"),
    [
        (1.7e9, 1.7e9),
        (0, 0),
        (float("nan"), None),
        (float("inf"), None),
        (-float("inf"), None),
        (1e300, None),
        (-1, None),
        (10**400, None),
        (True, None),
        ("5", None),
    ],
)
def test_a_timestamp_must_be_a_finite_plausible_number(value, kept):
    # bug: NaN/Infinity/huge values stored in sent.json or shown as dates, or OverflowError escaping
    assert jobclient._num(value) == kept


def record(rig, host, n=1) -> None:
    Sent(rig.store).add(Record(host.fp, "bee", n, "dub", "/o", 1.0, None))


def test_what_a_peer_lists_is_cleaned_before_it_is_shown_or_stored(rig, monkeypatch):
    # bug: terminal escapes, NaN or unbounded numbers from a peer shown and written to sent.json unchecked
    host = rig.host("bee")
    for n in (1, 2):
        record(rig, host, n)
    body = (
        b'{"jobs":[{"n":1,"label":"a\\u001b[31mred","status":"weird","created":NaN,"started":Infinity,'
        b'"ended":1e300,"exit":99999999,"error":"e\\u001b]0;x"},'
        b'{"n":2,"label":"ok","status":"failed","created":1700000000.5,"exit":3}]}'
    )
    speak(monkeypatch, "jlist", {"ok": True, "size": len(body)}, body)
    bad, good = sorted(jobclient.list_jobs(rig.store), key=lambda r: r.n)
    assert "\x1b" not in bad.label and "\x1b" not in (bad.error or "")
    assert (bad.status, bad.created, bad.started, bad.ended, bad.exit) == ("unknown", None, None, None, None)
    assert (good.status, good.created, good.exit) == ("failed", 1700000000.5, 3)

    def refuse(name):
        raise ValueError(name)

    stored = json.loads(Sent(rig.store).path.read_text(), parse_constant=refuse)  # no NaN or Infinity written
    assert stored[0]["last"]["ended"] is None


@pytest.mark.parametrize("n", ["1", 1.0, 1.5, True, 2**60, -1, None])
def test_a_listed_job_with_a_number_that_is_not_a_plain_int_is_ignored(rig, monkeypatch, n):
    # bug: "1" or True matching job 1, or a huge number stored
    host = rig.host("bee")
    record(rig, host)
    body = json.dumps({"jobs": [{"n": n, "label": "x", "status": "done"}]}).encode()
    speak(monkeypatch, "jlist", {"ok": True, "size": len(body)}, body)
    [row] = jobclient.list_jobs(rig.store)
    assert row.status == "unknown" and "no longer on" in row.note


@pytest.mark.parametrize("body", [b"[" * 100_000, b"\xff\xfe", b'{"jobs": 5}', b'{"jobs": [5]}', b"{}"])
def test_a_list_that_is_not_a_list_leaves_the_last_known_state(rig, monkeypatch, body):
    # bug: a malformed list crashing `dock jobs` (RecursionError, TypeError) instead of a note
    host = rig.host("bee")
    record(rig, host)
    speak(monkeypatch, "jlist", {"ok": True, "size": len(body)}, body)
    [row] = jobclient.list_jobs(rig.store)
    assert row.status == "unknown" and row.note


def test_a_list_over_the_size_limit_is_refused(rig):
    # bug: a peer making this machine read an unbounded answer
    host = rig.host("bee")
    record(rig, host)
    host.js.list = lambda owner: [{"n": 1, "label": "x" * (3 << 20)}]
    [row] = jobclient.list_jobs(rig.store, deadline=20)
    assert "can't be used" in row.note


@pytest.mark.parametrize("size", [-1, True, "5", 2.5, (2 << 20) + 1, None])
def test_a_log_answer_with_a_size_that_is_not_usable_is_refused(rig, tmp_path, monkeypatch, size):
    # bug: a negative or huge "size" read as the number of bytes to wait for
    host = rig.host("bee")
    job_id, _n, _out = finished(rig, tmp_path, host)
    speak(monkeypatch, "jlog", {"ok": True, "size": size, "status": "done"})
    with pytest.raises(JobError, match="can't be used"):
        jobclient.follow_log(rig.store, job_id, lambda _b: None, follow=False)


@pytest.mark.parametrize(
    "reply",
    [
        {"ok": True, "queued": -1, "running": False},
        {"ok": True, "queued": True, "running": False},
        {"ok": True, "queued": "1", "running": False},
        {"ok": True, "queued": 10**12, "running": False},
        {"ok": True, "queued": 0, "running": 1},
        {"ok": True, "queued": 0},
    ],
)
def test_a_check_answer_with_odd_counts_is_not_a_candidate(rig, tmp_path, monkeypatch, reply):
    # bug: queued=-5 or True ranking a machine first
    rig.host("bee")
    speak(monkeypatch, "jcheck", reply)
    got, why = jobclient.check_peer(rig.me, rig.peer("bee"), make_job(tmp_path), time.monotonic() + 5)
    assert got is None and why == "gave an answer that can't be used"
