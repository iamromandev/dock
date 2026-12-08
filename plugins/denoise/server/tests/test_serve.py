"""The HTTP server with a fake engine: no torch, no model."""

import http.client
import json
import struct
import threading

import numpy as np
import pytest

import serve


class Fake:
    name = "fake"

    def denoise(self, samples, rate=48000):
        return samples * 0.5


@pytest.fixture
def server():
    s = serve.make_server("127.0.0.1", 0, Fake())
    threading.Thread(target=s.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    yield s
    s.shutdown()
    s.server_close()


def wav(frames=4800, channels=1, rate=48000, bits=16, tag=None):
    tag = tag or (1 if bits == 16 else 3)
    width = bits // 8 * channels
    data = bytes(frames * width)
    if bits == 16:
        data = (np.full(frames * channels, 8192, "<i2")).tobytes()
    else:
        data = (np.full(frames * channels, 0.25, "<f4")).tobytes()
    fmt = struct.pack("<HHIIHH", tag, channels, rate, rate * width, width, bits)
    body = b"WAVEfmt " + struct.pack("<I", 16) + fmt + b"data" + struct.pack("<I", len(data)) + data
    return b"RIFF" + struct.pack("<I", len(body)) + body


def call(server, method, path, body=None, headers=None):
    c = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=10)
    c.request(method, path, body, {"Content-Type": "audio/wav", **(headers or {})})
    r = c.getresponse()
    return r.status, r.getheader("Content-Type"), r.read()


def test_binds_loopback_only(server):
    assert server.server_address[0] == "127.0.0.1"


def test_health_names_the_engine(server):
    status, _, data = call(server, "GET", "/health")
    assert (status, json.loads(data)) == (200, {"ok": True, "engine": "fake"})


@pytest.mark.parametrize(("channels", "bits"), [(1, 16), (2, 16), (1, 32), (2, 32)])
def test_valid_audio_comes_back_with_the_same_frames_and_channels(server, channels, bits):
    status, ctype, data = call(server, "POST", "/denoise", wav(4800, channels, bits=bits))
    assert (status, ctype) == (200, "audio/wav")
    out = serve.parse_wav(data)
    assert out.shape == (4800, channels)
    assert np.allclose(out, 0.125)  # the fake halves 0.25


@pytest.mark.parametrize(
    "body",
    [
        wav(rate=44100),
        wav(channels=3),
        wav(frames=61 * 48000 + 1),
        b"not a wav at all",
        b"",
    ],
    ids=["rate", "channels", "too-long", "garbage", "empty"],
)
def test_bad_audio_is_a_400_with_an_error(server, body):
    status, _, data = call(server, "POST", "/denoise", body)
    assert status == 400
    assert json.loads(data)["error"]


def test_a_61_second_clip_is_accepted(server):
    status, _, data = call(server, "POST", "/denoise", wav(61 * 48000))
    assert status == 200


@pytest.mark.parametrize(("method", "path"), [("GET", "/health"), ("POST", "/denoise")])
def test_a_foreign_host_header_is_403(server, method, path):
    body = wav() if method == "POST" else None
    assert call(server, method, path, body, {"Host": "evil.example:7867"})[0] == 403


def test_the_container_host_name_is_allowed(server):
    assert call(server, "GET", "/health", headers={"Host": "host.docker.internal:7867"})[0] == 200


def test_other_content_types_are_415(server):
    assert call(server, "POST", "/denoise", wav(), {"Content-Type": "text/plain"})[0] == 415


def test_other_methods_are_405(server):
    assert call(server, "PUT", "/denoise", b"x")[0] == 405


def status_of_headers_only(server, length):
    """The status for a POST that announces `length` bytes but never sends them: proves the body is not awaited."""
    c = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=10)
    c.putrequest("POST", "/denoise")
    c.putheader("Content-Type", "audio/wav")
    c.putheader("Content-Length", str(length))
    c.endheaders()
    return c.getresponse().status


def test_an_oversize_body_is_413(server):
    assert status_of_headers_only(server, serve.MAX_BODY + 1) == 413


def test_a_busy_server_is_503_before_the_body_is_read(server):
    assert serve._busy.acquire(blocking=False)
    try:
        assert status_of_headers_only(server, 1000) == 503
    finally:
        serve._busy.release()
