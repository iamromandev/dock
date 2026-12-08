"""The server client retries a busy server."""

from array import array

import pytest

from clients import client
from plugkit.cancel import Failure


class Call:
    def cancelled(self):
        return False


def fake(monkeypatch, statuses):
    seen = []

    def request(base, path, body, call, **kw):
        seen.append(1)
        status = statuses[min(len(seen), len(statuses)) - 1]
        return status, (body if status == 200 else b'{"error": "busy"}')

    monkeypatch.setattr(client.net, "request", request)
    monkeypatch.setattr(client, "BACKOFF", 0)
    return seen


def test_a_busy_503_is_retried_until_the_server_takes_it(monkeypatch):
    seen = fake(monkeypatch, [503, 503, 200])
    out = client.denoise("http://x:1", array("f", [0.5] * 100), 1, Call())
    assert len(seen) == 3 and len(out) == 100


def test_a_server_that_stays_busy_fails_after_a_few_tries(monkeypatch):
    seen = fake(monkeypatch, [503])
    with pytest.raises(Failure, match="503"):
        client.denoise("http://x:1", array("f", [0.5] * 100), 1, Call())
    assert len(seen) == client.RETRIES + 1


def test_other_errors_are_not_retried(monkeypatch):
    seen = fake(monkeypatch, [500])
    with pytest.raises(Failure):
        client.denoise("http://x:1", array("f", [0.5] * 100), 1, Call())
    assert len(seen) == 1
