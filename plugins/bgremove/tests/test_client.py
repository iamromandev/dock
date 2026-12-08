"""The server client retries a busy server and checks the mask it gets back."""

import io

import pytest
from PIL import Image

from clients import client
from plugkit.cancel import Cancelled, Failure


class Call:
    def cancelled(self):
        return False


def png(size, mode="L"):
    buf = io.BytesIO()
    Image.new(mode, size).save(buf, "PNG")
    return buf.getvalue()


def fake(monkeypatch, statuses, reply):
    seen = []

    def request(base, path, body, call, **kw):
        seen.append(1)
        status = statuses[min(len(seen), len(statuses)) - 1]
        return status, (reply if status == 200 else b'{"error": "busy"}')

    monkeypatch.setattr(client.net, "request", request)
    monkeypatch.setattr(client, "BACKOFF", 0.01)
    monkeypatch.setattr(client, "MAX_STEP", 0.02)
    return seen


def test_a_busy_503_is_retried_until_the_server_takes_it(monkeypatch):
    seen = fake(monkeypatch, [503, 503, 200], png((64, 64)))
    assert client.mask("http://x:1", b"png", (64, 64), Call()).size == (64, 64)
    assert len(seen) == 3


def test_a_server_busy_for_longer_than_a_few_tries_is_still_waited_for(monkeypatch):
    seen = fake(monkeypatch, [503] * 12 + [200], png((64, 64)))  # one inference takes 10 s, more than 4 short retries
    assert client.mask("http://x:1", b"png", (64, 64), Call()).size == (64, 64)
    assert len(seen) == 13


def test_a_server_that_stays_busy_fails_with_the_503_at_the_timeout(monkeypatch):
    seen = fake(monkeypatch, [503], b"")
    monkeypatch.setattr(client, "TIMEOUT", 0.3)
    with pytest.raises(Failure, match="503"):
        client.mask("http://x:1", b"png", (64, 64), Call())
    assert len(seen) > 5


def test_a_cancel_ends_the_wait_for_a_busy_server(monkeypatch):
    class Gone(Call):
        def cancelled(self):
            return True

    fake(monkeypatch, [503], b"")
    with pytest.raises(Cancelled):
        client.mask("http://x:1", b"png", (64, 64), Gone())


def test_other_errors_are_not_retried(monkeypatch):
    seen = fake(monkeypatch, [500], b"")
    with pytest.raises(Failure):
        client.mask("http://x:1", b"png", (64, 64), Call())
    assert len(seen) == 1


@pytest.mark.parametrize("reply", [b"not a png", png((32, 32)), png((64, 64), "RGB")], ids=["garbage", "size", "mode"])
def test_a_broken_answer_is_a_failure(monkeypatch, reply):
    fake(monkeypatch, [200], reply)
    with pytest.raises(Failure, match="broken answer"):
        client.mask("http://x:1", b"png", (64, 64), Call())
