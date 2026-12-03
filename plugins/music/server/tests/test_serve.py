import base64
from array import array
import http.client
import json
import os
import socket
import sys
import threading

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
import serve

RATE = 32000


@pytest.fixture(autouse=True)
def no_torch(monkeypatch):
    monkeypatch.setattr(serve, "_seed", lambda seed: None)


def body(**over):
    return json.dumps({"prompt": "calm piano", "seconds": 30, "seed": None, **over})


@pytest.mark.parametrize(
    "raw",
    [
        "not json",
        "[]",
        json.dumps({"seconds": 5}),
        body(prompt="   "),
        body(prompt="x" * 501),
        body(seconds=0),
        body(seconds=91),
        body(seconds=True),
        body(seconds=2.5),
        body(seed=-1),
        body(seed=True),
        body(seed="7"),
    ],
)
def test_parse_refuses_bad_requests(raw):
    with pytest.raises(ValueError):
        serve.parse(raw)


def test_parse_accepts_a_good_request():
    assert serve.parse(body(prompt=" calm piano ", seconds=12, seed=3)) == {
        "prompt": "calm piano", "seconds": 12, "seed": 3}


@pytest.mark.parametrize(
    ("seconds", "want"),
    [(1, [1]), (30, [30]), (45, [30, 15]), (50, [30, 20]), (70, [30, 20, 20]), (90, [30, 20, 20, 20])],
)
def test_plan_passes(seconds, want):
    assert serve.plan_passes(seconds) == want


def fake_backend(calls, short=0):
    """Like MusicGen: a pass gives `short` samples less than asked for."""
    def backend(prompt, seconds, prompt_audio):
        calls.append((prompt, seconds, prompt_audio))
        n = seconds * RATE - short
        return [0.1] * n

    return backend


def ramp_backend(calls, short=0):
    """A ramp of int16 values: a fresh pass continues after the last sample of the prompt audio it was given."""
    def backend(prompt, seconds, prompt_audio):
        calls.append((prompt, seconds, prompt_audio))
        head = list(prompt_audio) if prompt_audio is not None else []
        n = seconds * RATE - len(head) - short
        nxt = head[-1] + 1 if head else -32768
        return head + [(nxt + 32768 + i) % 65536 - 32768 for i in range(n)]

    return backend


def ramp(n):
    return [i % 65536 - 32768 for i in range(n)]


def test_generate_joins_passes_into_one_gapless_ramp_and_continues_from_the_kept_tail(monkeypatch):
    # catches: an off-by-one in the cut that drops or repeats a sample at a join, or a tail taken from the wrong place
    calls, steps, cleared = [], [], []
    monkeypatch.setattr(serve, "_backend", ramp_backend(calls))
    monkeypatch.setattr(serve, "_clear_cache", lambda: cleared.append(True))
    pcm, seed = serve.generate({"prompt": "p", "seconds": 70, "seed": 5}, lambda i, n: steps.append((i, n)))
    assert seed == 5
    got = array("h")
    got.frombytes(pcm)
    assert list(got) == ramp(70 * RATE)
    assert len(calls) == 3
    assert calls[0][2] is None
    kept = [30 * RATE, 50 * RATE]
    for call_, k in zip(calls[1:], kept, strict=True):
        assert list(call_[2]) == ramp(k)[-10 * RATE:]
    assert [c[1] for c in calls] == [31, 31, 31]  # new seconds (+ overlap later) + 1 s spare per pass
    assert steps == [(1, 3), (2, 3), (3, 3)]
    assert cleared == [True]


def test_a_pass_that_gives_too_little_audio_is_an_error(monkeypatch):
    # catches: a short pass silently joined, giving a clip shorter than asked or a gap at the join
    monkeypatch.setattr(serve, "_backend", fake_backend([], short=serve.SPARE * RATE + 1))
    monkeypatch.setattr(serve, "_clear_cache", lambda: None)
    with pytest.raises(Exception, match="too little audio"):
        serve.generate({"prompt": "p", "seconds": 5, "seed": 1}, lambda i, n: None)


def test_generate_stops_when_the_client_leaves_between_passes(monkeypatch):
    # catches: the server going on for minutes of GPU work after the client hung up
    calls, cleared, steps = [], [], []
    monkeypatch.setattr(serve, "_backend", fake_backend(calls))
    monkeypatch.setattr(serve, "_clear_cache", lambda: cleared.append(True))
    with pytest.raises(serve._ClientGone):
        serve.generate({"prompt": "p", "seconds": 45, "seed": 1}, lambda i, n: steps.append(i),
                       alive=lambda: not steps)
    assert len(calls) == 1
    assert cleared == [True]


def test_a_queued_request_whose_client_left_never_runs(monkeypatch):
    calls = []
    monkeypatch.setattr(serve, "_backend", fake_backend(calls))
    monkeypatch.setattr(serve, "_clear_cache", lambda: None)
    with pytest.raises(serve._ClientGone):
        serve.generate({"prompt": "p", "seconds": 5, "seed": 1}, lambda i, n: None, alive=lambda: False)
    assert calls == []


def test_peer_alive_sees_a_closed_connection():
    a, b = socket.socketpair()
    try:
        assert serve.peer_alive(a)
        b.close()
        assert not serve.peer_alive(a)
    finally:
        a.close()


def test_passes_that_come_out_a_little_short_still_give_the_exact_length(monkeypatch):
    # catches: 45 s asked, 44.88 s written, because each MusicGen pass yields ~0.1 s less than asked
    calls = []
    monkeypatch.setattr(serve, "_backend", fake_backend(calls, short=RATE // 10))
    monkeypatch.setattr(serve, "_clear_cache", lambda: None)
    pcm, _ = serve.generate({"prompt": "p", "seconds": 45, "seed": 1}, lambda i, n: None)
    assert len(pcm) == 45 * RATE * 2
    assert len(calls[1][2]) == 10 * RATE  # the tail is cut from exactly the first 30 s


def test_generate_picks_a_seed_when_none_given_and_clears_cache_on_failure(monkeypatch):
    cleared = []

    def boom(prompt, seconds, prompt_audio):
        raise RuntimeError("x")

    monkeypatch.setattr(serve, "_backend", boom)
    monkeypatch.setattr(serve, "_clear_cache", lambda: cleared.append(True))
    with pytest.raises(RuntimeError):
        serve.generate({"prompt": "p", "seconds": 5, "seed": None}, lambda i, n: None)
    assert cleared == [True]
    monkeypatch.setattr(serve, "_backend", fake_backend([]))
    _, seed = serve.generate({"prompt": "p", "seconds": 1, "seed": None}, lambda i, n: None)
    assert 0 <= seed < 2**32


@pytest.fixture
def httpd(monkeypatch):
    def fake_generate(req, on_step, alive=None):
        if req["prompt"] == "boom":
            raise RuntimeError("bad\nthing")
        on_step(1, 1)
        return b"\x01\x00" * RATE, 9

    monkeypatch.setattr(serve, "generate", fake_generate)
    s = serve.make_server("127.0.0.1", 0)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield s
    s.shutdown()
    s.server_close()


def call(s, method, path, data=None, headers=None):
    c = http.client.HTTPConnection("127.0.0.1", s.server_address[1], timeout=5)
    c.request(method, path, body=data, headers={"Content-Type": "application/json", **(headers or {})})
    r = c.getresponse()
    return r.status, r.read().decode()


def test_health_lists_the_model(httpd):
    status, text = call(httpd, "GET", "/health")
    assert status == 200
    assert json.loads(text)["models"] == ["musicgen-small"]


def test_generate_streams_steps_then_audio(httpd):
    status, text = call(httpd, "POST", "/generate", body(seed=9))
    out = [json.loads(line) for line in text.splitlines()]
    assert status == 200
    assert out[0] == {"step": 0, "steps": 1}  # sent before any model work, so a first-run download is no silence
    assert out[1] == {"step": 1, "steps": 1}
    assert out[2]["seed"] == 9
    assert out[2]["sample_rate"] == RATE
    assert base64.b64decode(out[2]["audio"]) == b"\x01\x00" * RATE
    assert len(out) == 3


def test_generate_failure_is_an_error_line_and_bad_input_is_400_or_413(httpd):
    status, text = call(httpd, "POST", "/generate", body(prompt="boom"))
    assert status == 200
    assert list(json.loads(text.splitlines()[-1])) == ["error"]
    assert call(httpd, "POST", "/generate", "nope")[0] == 400
    assert call(httpd, "POST", "/generate", "x" * (serve.MAX_BODY + 1))[0] == 413


def test_main_binds_loopback_on_dock_port_then_music_port_then_7865(monkeypatch):
    seen = []

    class Stub:
        def serve_forever(self):
            pass

    monkeypatch.setattr(serve, "make_server", lambda host, port: seen.append((host, port)) or Stub())
    monkeypatch.delenv("DOCK_SERVER_PORT", raising=False)
    monkeypatch.delenv("DOCK_MUSIC_PORT", raising=False)
    serve.main()
    monkeypatch.setenv("DOCK_MUSIC_PORT", "7999")
    serve.main()
    monkeypatch.setenv("DOCK_SERVER_PORT", "7998")
    serve.main()
    assert seen == [("127.0.0.1", 7865), ("127.0.0.1", 7999), ("127.0.0.1", 7998)]


@pytest.fixture
def real_httpd():
    s = serve.make_server("127.0.0.1", 0)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield s
    s.shutdown()
    s.server_close()


def test_a_pass_shortfall_reaches_the_client_as_an_error_line(real_httpd, monkeypatch):
    monkeypatch.setattr(serve, "_backend", fake_backend([], short=serve.SPARE * RATE + 1))
    monkeypatch.setattr(serve, "_clear_cache", lambda: None)
    _, text = call(real_httpd, "POST", "/generate", body(seconds=5))
    last = json.loads(text.splitlines()[-1])
    assert list(last) == ["error"]
    assert "too little audio" in last["error"]


def test_generate_needs_a_json_content_type(httpd):
    assert call(httpd, "POST", "/generate", body(), {"Content-Type": "text/plain"})[0] == 415
    assert call(httpd, "POST", "/generate", body(), {"Content-Type": "application/json; charset=utf-8"})[0] == 200


def test_a_foreign_host_header_is_refused(httpd):
    port = httpd.server_address[1]
    assert call(httpd, "POST", "/generate", body(), {"Host": f"evil.example:{port}"})[0] == 403
    assert call(httpd, "GET", "/health", None, {"Host": "evil.example"})[0] == 403
    assert call(httpd, "GET", "/health", None, {"Host": f"localhost:{port}"})[0] == 200
    assert call(httpd, "GET", "/health", None, {"Host": f"host.docker.internal:{port}"})[0] == 200


def test_a_stalled_client_times_out():
    assert serve.Handler.timeout == 30
