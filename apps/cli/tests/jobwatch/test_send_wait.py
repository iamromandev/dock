"""`dock jobs send --wait`: it watches the job it sent and returns the watch's exit code. Sending is faked."""

from pathlib import Path
from types import SimpleNamespace

import pytest
from hostkit.mesh import jobclient
from src.commands import jobs as cli_jobs
from watchkit import run


@pytest.fixture
def sending(monkeypatch, fake):
    """send is faked to give "bee-7"; `_watch` records its arguments and returns `.code`."""
    state = SimpleNamespace(watched=[], code=0, send_error=None)
    monkeypatch.setattr(cli_jobs, "_dirs", lambda store, given: (Path("/in"), Path("/out"), False))
    monkeypatch.setattr(cli_jobs, "_plugin_job", lambda store, words, *a: SimpleNamespace(label="dub x"))
    monkeypatch.setattr(
        jobclient, "choose_peer", lambda store, job, on=None: (SimpleNamespace(name="bee"), [])
    )

    def send(store, job, peer, **kw):
        if state.send_error is not None:
            raise state.send_error
        return "bee-7"

    def watch(store, ids, **kw):
        state.watched.append((ids, kw))
        return state.code

    monkeypatch.setattr(jobclient, "send", send)
    monkeypatch.setattr(cli_jobs, "_watch", watch)
    return state


def test_wait_watches_the_sent_job_and_returns_the_watch_exit_code(sending):
    # bug: --wait is ignored, or its exit code is lost (AC11)
    sending.code = 1
    code, out, _ = run(["send", "--wait", "dm", "x"])
    assert code == 1 and "sent bee-7 to bee" in out
    assert sending.watched == [(["bee-7"], {"get": True, "quiet": False, "tty": False})]


def test_no_get_and_quiet_reach_the_watch(sending):
    # bug: the switches of send are not passed on (AC5, AC10)
    run(["send", "--wait", "--no-get", "--quiet", "dm", "x"])
    assert sending.watched[0][1]["get"] is False and sending.watched[0][1]["quiet"] is True


def test_without_wait_nothing_is_watched(sending):
    # bug: every send waits
    assert run(["send", "dm", "x"])[0] == 0 and sending.watched == []


def test_a_failed_send_does_not_watch(sending):
    # bug: a job that was never sent is watched (AC11)
    sending.send_error = jobclient.JobError("bee doesn't accept jobs")
    code, _, err = run(["send", "--wait", "dm", "x"])
    assert (code, sending.watched) == (1, []) and "doesn't accept jobs" in err


@pytest.mark.parametrize(
    "argv",
    [
        ["send", "--no-get", "dm", "x"],
        ["send", "--quiet", "dm", "x"],
        ["send", "--wait", "--wait", "dm", "x"],
        ["send", "--wait=1", "dm", "x"],
    ],
)
def test_the_wait_options_need_wait_and_take_no_value(sending, argv):
    # bug: --no-get or --quiet silently ignored on a send that does not wait (usage error 2)
    code, _, err = run(argv)
    assert (code, sending.watched, "usage: dock jobs" in err) == (2, [], True)
