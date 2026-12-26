"""The client of the helper, against a stand-in that answers what the test says."""

import threading
from typing import Any

import pytest

from clients import client
from driver import LOST, StandIn
from plugkit import cancel, rpc
from plugkit.cancel import Call, Failure

ID = "20261226-143205"
MIC: dict[str, Any] = {"id": "BuiltIn", "name": "MacBook Pro Microphone", "default": True}
KEPT: dict[str, Any] = {"recording": "20261224-090000", "started": "2026-12-24 09:00:00", "seconds": 61.5}


@pytest.fixture
def helper(monkeypatch):
    server = StandIn()
    monkeypatch.setenv(client.URL_VAR, server.url)
    monkeypatch.setattr(client, "EVERY", 0.001)
    yield server
    cancel.cancelled.clear()
    server.close()


@pytest.fixture
def ctx(tmp_path):
    (tmp_path / "token").write_text("abc123")
    return rpc.Context(str(tmp_path), None, None, Call(), str(tmp_path))


def test_a_request_carries_the_token_and_its_answer_is_read(helper, ctx):
    helper.answers = {"/ready": [(200, {"mics": [MIC], "kept": [KEPT]})]}
    ready = client.ready(ctx, 60)
    assert (ready.mics, ready.kept) == ([client.Mic(**MIC)], [client.Kept(**KEPT)])
    assert helper.asked == [("/ready", "abc123", {"seconds": 60})]


@pytest.mark.parametrize("status, error, words", [
    (401, "wrong or missing token", "dock server stop dev.dock.record"),
    (501, "ffmpeg is missing:\x1b[2J brew install ffmpeg", r"missing:\\x1b\[2J brew install ffmpeg"),
])
def test_a_refusal_gives_its_reason_in_words_the_user_can_act_on(helper, ctx, status, error, words):
    helper.answers = {"/ready": [(status, {"error": error})]}
    with pytest.raises(client.Refused, match=words):
        client.ready(ctx, 60)


@pytest.mark.parametrize("missing", ["token", "data folder", "helper"])
def test_without_a_helper_the_user_reads_how_to_approve_it(ctx, monkeypatch, tmp_path, missing):
    gone = StandIn()
    gone.close()
    monkeypatch.setenv(client.URL_VAR, gone.url)
    if missing == "token":
        (tmp_path / "token").unlink()
    if missing == "data folder":
        ctx.data_dir = None
    with pytest.raises(client.Down, match=r"helper is not running.*dock plugin install"):
        client.ready(ctx, 60)


@pytest.mark.parametrize("name", ["../token", f"{ID}.part.m4a"])
def test_a_file_name_that_is_not_a_recording_is_not_taken_from_the_helper(helper, ctx, name):
    helper.answers = {"/stop": [(200, {"file": name, "seconds": 5, "ended": None, "bytes": 5, "whole": True})]}
    with pytest.raises(Failure, match="cannot be read"):
        client.stop(ctx, ID)


def test_leave_still_reaches_the_helper_after_a_cancel(helper, ctx):
    helper.answers = {"/leave": [(200, {"kept": True}), (200, {"kept": False})]}
    cancel.cancelled.set()
    ctx.call.stop()
    assert [client.leave(ctx, ID), client.leave(ctx, ID)] == [True, False]
    assert helper.asked[0] == ("/leave", "abc123", {"recording": ID})


def test_leave_gives_up_on_a_helper_that_hangs(helper, ctx, monkeypatch):
    monkeypatch.setattr(client, "LEAVE", 0.05)
    release = threading.Event()
    helper.answers = {"/leave": [lambda body: (release.wait(10), (200, {"kept": True}))[1]]}
    assert client.leave(ctx, ID) is None
    assert not release.is_set()
    release.set()


def test_the_watch_outlives_failed_requests_and_the_end_of_the_recording_but_not_the_run(helper, ctx):
    helper.answers = {"/state": [(LOST, {}), (500, {"error": "x"}), (200, {"seconds": "?"}),
                                 (200, {"seconds": 4.5, "ended": "limit"})]}
    before = set(threading.enumerate())
    with client.Watch(ctx, ID) as watch:
        helper.until("/state", 7)  # also once it has ended: the helper then knows that it is still being saved
        assert watch.state == client.State(4.5, "limit") and not watch.gone
    assert [t for t in threading.enumerate() if t not in before and "_run" in t.name] == []


def test_a_helper_that_answers_no_more_counts_as_gone(helper, ctx, monkeypatch):
    monkeypatch.setattr(client, "GONE", 0.0)
    helper.answers = {"/state": [(LOST, {})]}
    with client.Watch(ctx, ID) as watch:
        helper.until("/state", 3)
        assert watch.gone
