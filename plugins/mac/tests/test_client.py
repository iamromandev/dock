"""The client of the helper, against a stand-in that answers what the test says."""

import json
from typing import Any

import pytest

from clients import client
from driver import StandIn
from plugkit import rpc
from plugkit.cancel import Call, Failure

ITEM: dict[str, Any] = {"id": "i1", "category": "dev", "name": "uv", "path": "/Users/me/.cache/uv", "size": 5, "state": "selected",
        "reason": None}
FOUND = {"done": True, "items": [ITEM], "skipped": [], "more": 0}


@pytest.fixture
def helper(monkeypatch):
    server = StandIn()
    monkeypatch.setenv(client.URL_VAR, server.url)
    monkeypatch.setattr(client, "POLL", 0.001)
    monkeypatch.setattr(client, "RETRY", 0.001)
    yield server
    server.close()


@pytest.fixture
def ctx(tmp_path):
    (tmp_path / "token").write_text("abc123")
    return rpc.Context(str(tmp_path), None, None, Call(), str(tmp_path))


def test_a_scan_is_asked_with_the_token_and_polled_until_it_is_done(helper, ctx, capsys):
    helper.answers = [(200, {"scan": "s1"}), (200, {"done": False, "files": 1200, "bytes": 3_000_000}), (200, FOUND)]
    assert client.scan(ctx, ["dev"]) == client.Found([client.Item(**ITEM)], [])
    assert helper.asked == [("/scan", "abc123", {"categories": ["dev"]}), ("/scan/poll", "abc123", {"scan": "s1"}),
                            ("/scan/poll", "abc123", {"scan": "s1"})]
    bars = [json.loads(line)["params"] for line in capsys.readouterr().out.splitlines()]
    assert [(b["message"], b.get("done", False)) for b in bars] == [
        ("scanning", False), ("scanning: 1,200 files, 3.0 MB", False), ("scanned", True)]


@pytest.mark.parametrize("status, error, words", [
    (400, "dock mac needs macOS 15 or later", "macOS 15"),
    (401, "wrong or missing token", "dock server stop dev.dock.mac"),
    (409, "a scan is already running", "wait a few seconds"),
    (500, "the scan failed (ValueError)", "ValueError"),
])
def test_a_refused_scan_says_why_in_words_the_user_can_act_on(helper, ctx, status, error, words):
    helper.answers = [(status, {"error": error})]
    with pytest.raises(Failure, match=words):
        client.scan(ctx, ["dev"])


@pytest.mark.parametrize("missing", ["token", "data folder", "helper"])
def test_without_a_helper_the_user_reads_how_to_approve_it(ctx, monkeypatch, tmp_path, missing):
    gone = StandIn()
    gone.close()
    monkeypatch.setenv(client.URL_VAR, gone.url)
    if missing == "token":
        (tmp_path / "token").unlink()
    if missing == "data folder":
        ctx.data_dir = None
    with pytest.raises(client.Down, match=r"helper is not running.*dock plugin install") as e:
        client.scan(ctx, ["dev"])
    assert client.URL_VAR not in str(e.value)


def test_a_removal_waits_while_the_helper_removes_something_else(helper, ctx):
    busy = (409, {"error": "another item is being removed"})
    helper.answers = [busy, busy, (200, {"result": "moved", "reason": None, "bytes": 5})]
    item = client.Item(**ITEM)
    assert client.remove(ctx, item, "trash") == client.Outcome(item, "moved", None, 5)
    assert helper.asked == [("/remove", "abc123", {"item": "i1", "mode": "trash"})] * 3


def test_an_id_that_ended_is_told_apart_from_a_failure(helper, ctx):
    helper.answers = [(410, {"error": "no such item"})]
    with pytest.raises(client.Stale):
        client.remove(ctx, client.Item(**ITEM), "trash")
