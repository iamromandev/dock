"""jobwatch.targets and jobwatch.watch with a scripted list_jobs, clock and sleep."""

import pytest
from hostkit.mesh import jobclient, jobwatch
from hostkit.mesh.jobclient import JobError, Record, Row, Sent
from hostkit.mesh.jobwatch import Ended, Reach, Waiting


@pytest.fixture
def store(make_machine):
    return make_machine("me")[0]


def add(store, peer, n, status, sent):
    last = None if status is None else {"n": n, "status": status}
    Sent(store).add(Record(f"fp-{peer}", peer, n, f"job {n}", "/o", sent, last))
    return (f"fp-{peer}", n)


def row(peer, n, status="running", reach="ok", note=None):
    return Row(f"{peer}-{n}", peer, n, f"job {n}", status, None, 1.0, 5.0, None, None, 1.0, note, None, reach)


class Script:
    """list_jobs replaced: each call answers {"peer-n": (status, reach, note)} of the next round for the keys asked."""

    def __init__(self, monkeypatch, rounds):
        self.rounds, self.asked, self.now = list(rounds), [], 0.0
        self.slept: list[float] = []
        monkeypatch.setattr(jobclient, "list_jobs", self.list_jobs)

    def list_jobs(self, store, *, only=None, **kw):
        self.asked.append(set(only))
        answer = self.rounds.pop(0)
        self.now += self.cost
        out = []
        for fp, n in sorted(only):
            peer = fp[3:]
            if f"{peer}-{n}" in answer:
                status, reach, note = answer[f"{peer}-{n}"]
                out.append(row(peer, n, status, reach, note))
        return out

    cost = 0.5

    def sleep(self, seconds):
        self.slept.append(seconds)

    def clock(self):
        return self.now

    def run(self, store, keys, **kw):
        return list(jobwatch.watch(store, keys, sleep=self.sleep, clock=self.clock, **kw))


def test_with_no_ids_the_unfinished_jobs_are_watched_oldest_first(store):
    # bug: a done job is watched again, or a job never looked at is left out (AC1)
    a = add(store, "bee", 1, "running", 10.0)
    add(store, "bee", 2, "done", 20.0)
    c = add(store, "cat", 3, None, 5.0)
    d = add(store, "cat", 4, "queued", 30.0)
    assert jobwatch.targets(store, []) == [c, a, d]


def test_with_nothing_unfinished_there_are_no_targets(store):
    # bug: finished jobs are watched when no id is named (AC1)
    add(store, "bee", 1, "failed", 1.0)
    assert jobwatch.targets(store, []) == []


def test_named_ids_are_resolved_in_order_without_duplicates_and_an_unknown_one_raises(store):
    # bug: a typo polls for ever, or a repeated id is reported twice (AC2)
    a = add(store, "bee", 1, "done", 1.0)
    b = add(store, "bee", 2, "running", 2.0)
    assert jobwatch.targets(store, ["bee-2", "bee-1", "bee-2"]) == [b, a]
    with pytest.raises(JobError, match="no job"):
        jobwatch.targets(store, ["bee-1", "bee-9"])


def test_each_round_asks_only_for_the_jobs_still_watched_and_waits_out_the_interval(store, monkeypatch):
    # bug: finished jobs are asked again, or the pause ignores the time the round took (AC3)
    a, b = add(store, "bee", 1, "running", 1.0), add(store, "cat", 2, "running", 2.0)
    s = Script(
        monkeypatch,
        [
            {"bee-1": ("running", "ok", None), "cat-2": ("queued", "ok", None)},
            {"bee-1": ("done", "ok", None), "cat-2": ("running", "ok", None)},
            {"cat-2": ("done", "ok", None)},
        ],
    )
    events = s.run(store, [a, b])
    assert s.asked == [{a, b}, {a, b}, {b}]
    assert s.slept == [9.5, 9.5]
    assert [type(e) for e in events] == [Waiting, Ended, Waiting, Ended]
    assert events[0].counts == {"queued": 1, "running": 1}
    assert [e.row.id for e in events if isinstance(e, Ended)] == ["bee-1", "cat-2"]


def test_a_job_retried_while_watched_is_still_watched_and_ends_once(store, monkeypatch):
    # bug: a job seen running and then queued again (retry) is dropped from the watch or reported twice (AC3)
    a = add(store, "bee", 1, "queued", 1.0)
    rounds = [{"bee-1": (st, "ok", None)} for st in ("queued", "running", "queued", "running", "done")]
    s = Script(monkeypatch, rounds)
    events = s.run(store, [a])
    assert s.asked == [{a}] * 5
    assert [e.row.id for e in events if isinstance(e, Ended)] == ["bee-1"]


def test_done_failed_and_cancelled_all_end_and_a_job_done_at_the_start_needs_no_wait(store, monkeypatch):
    # bug: only "done" counts as the end, or a finished job still waits one interval (AC2, AC4)
    keys = [add(store, "bee", i, "running", float(i)) for i in (1, 2, 3)]
    s = Script(
        monkeypatch,
        [
            {
                "bee-1": ("done", "ok", None),
                "bee-2": ("failed", "ok", None),
                "bee-3": ("cancelled", "ok", None),
            }
        ],
    )
    events = s.run(store, keys)
    assert [(type(e), e.row.status) for e in events] == [
        (Ended, "done"), (Ended, "failed"), (Ended, "cancelled")
    ]  # fmt: skip
    assert s.slept == []


def test_a_job_deleted_on_its_peer_or_whose_peer_is_unpaired_ends_as_gone(store, monkeypatch):
    # bug: a deleted job is watched for ever (AC7)
    a, b = add(store, "bee", 1, "running", 1.0), add(store, "cat", 2, "running", 2.0)
    s = Script(
        monkeypatch,
        [
            {
                "bee-1": ("running", "gone", "no longer on bee"),
                "cat-2": ("running", "gone", "no longer paired"),
            }
        ],
    )
    events = s.run(store, [a, b])
    assert [(e.row.id, e.row.reach, e.row.note) for e in events] == [
        ("bee-1", "gone", "no longer on bee"), ("cat-2", "gone", "no longer paired")
    ]  # fmt: skip


def test_a_job_removed_from_the_record_here_ends_as_gone(store, monkeypatch):
    # bug: `dock jobs rm` in another terminal leaves the watch waiting for a job that can no longer be listed (R7)
    a, b = add(store, "bee", 1, "running", 1.0), add(store, "bee", 2, "running", 2.0)
    s = Script(monkeypatch, [{"bee-1": ("running", "ok", None)}, {"bee-1": ("done", "ok", None)}])
    events = s.run(store, [a, b])
    gone = [e for e in events if isinstance(e, Ended) and e.row.reach == "gone"]
    assert [(e.row.id, e.row.note) for e in gone] == [("bee-2", "removed on this machine")]
    assert [e.row.id for e in events if isinstance(e, Ended)] == ["bee-2", "bee-1"]


def test_an_unreachable_peer_is_announced_once_and_once_when_back_and_its_job_still_ends(store, monkeypatch):
    # bug: a line every round while the peer is down, or a stale "done" taken as the end of the job (AC8)
    a = add(store, "bee", 1, "running", 1.0)
    down = ("done", "unreachable", "can't talk to bee: refused: last known state")
    s = Script(
        monkeypatch,
        [
            {"bee-1": down},
            {"bee-1": down},
            {"bee-1": ("running", "ok", None)},
            {"bee-1": ("done", "ok", None)},
        ],
    )
    events = s.run(store, [a])
    reach = [e for e in events if isinstance(e, Reach)]
    assert [(e.peer, e.ok) for e in reach] == [("bee", False), ("bee", True)]
    assert "can't talk to bee" in reach[0].note
    assert [type(e) for e in events] == [Reach, Waiting, Waiting, Reach, Waiting, Ended]
    assert len(s.asked) == 4


def test_ctrl_c_in_the_pause_or_the_round_propagates(store, monkeypatch):
    # bug: KeyboardInterrupt swallowed so the watch cannot be stopped (AC9)
    a = add(store, "bee", 1, "running", 1.0)
    s = Script(monkeypatch, [{"bee-1": ("running", "ok", None)}])

    def interrupted(_seconds):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        list(jobwatch.watch(store, [a], sleep=interrupted, clock=s.clock))


def test_a_slow_round_does_not_sleep_a_negative_time(store, monkeypatch):
    # bug: sleep(interval - elapsed) goes negative after a slow round and raises
    a = add(store, "bee", 1, "running", 1.0)
    s = Script(monkeypatch, [{"bee-1": ("running", "ok", None)}, {"bee-1": ("done", "ok", None)}])
    s.cost = 25.0
    s.run(store, [a])
    assert s.slept == [0]


def test_job_ids_are_the_ids_of_the_keys_in_order(store):
    # bug: the "watching ..." line names jobs in another order or by a stale peer name
    a, b = add(store, "bee", 2, "running", 1.0), add(store, "cat", 5, "running", 2.0)
    assert jobwatch.job_ids(store, [b, a]) == ["cat-5", "bee-2"]
