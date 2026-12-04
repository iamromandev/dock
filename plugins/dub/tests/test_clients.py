"""clients.whisper and clients.narrate against local fake servers (a thread each)."""

import base64
import io
import json
import socket
import threading
import time
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from clients import narrate, whisper
from plugkit import cancel
from plugkit.cancel import Failure

REAL_PAUSE = narrate.pause  # before the autouse fixture replaces it


class Fake:
    """A local HTTP server. `replies` is a list of (status, body bytes or None to hang) used one per request, the
    last repeating; `requests` records (path, content type, body)."""

    def __init__(self, replies):
        self.replies, self.requests = list(replies), []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                outer.requests.append((self.path, self.headers.get("Content-Type"), body))
                status, data = outer.replies[min(len(outer.requests), len(outer.replies)) - 1]
                if data is None:
                    time.sleep(1)
                    data, status = b"{}", 200
                try:
                    self.send_response(status)
                    self.send_header("Content-Length", str(len(data)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(data)
                except OSError:
                    pass

            def log_message(self, format, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()


@pytest.fixture(autouse=True)
def no_wait(monkeypatch):
    """The wait before a retry is recorded, not slept (the first test of it uses the real one)."""
    waits = []
    monkeypatch.setattr(narrate, "pause", lambda call, seconds: waits.append(seconds))
    return waits


@pytest.fixture
def fake():
    made = []

    def make(*replies):
        made.append(Fake(replies))
        return made[-1]

    yield make
    for f in made:
        f.server.shutdown()
        f.server.server_close()


def dead_url():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return f"http://127.0.0.1:{s.getsockname()[1]}"


def js(obj):
    return json.dumps(obj).encode()


def speech(n=100):
    return js({"audio": base64.b64encode(b"\x01\x00" * n).decode(), "sample_rate": 24000})


OK = js({"language": "en", "segments": [{"start": 0.5, "end": 2, "text": " Hello   there "}]})


# whisper

def test_whisper_posts_the_pcm_with_the_language_and_reads_segments(fake):
    # catches: a wrong path, query or content type, or segments not parsed into (start, end, text)
    f = fake((200, OK))
    assert whisper.transcribe(f.url, b"\0" * 64000, cancel.Call(), "en") == ("en", [(0.5, 2.0, "Hello there")])
    assert f.requests == [("/transcribe?language=en", "application/octet-stream", b"\0" * 64000)]


def test_whisper_without_a_language_sends_no_query(fake):
    # catches: "?language=None" being sent
    f = fake((200, OK))
    whisper.transcribe(f.url, b"\0" * 64, cancel.Call())
    assert f.requests[0][0] == "/transcribe"


@pytest.mark.parametrize("reply", [
    (200, js({"language": "en", "segments": [{"start": 2, "end": 1, "text": "x"}]})),
    (200, b"not json"),
    (200, js({"segments": []})),
])
def test_whisper_broken_answers_fail_naming_the_server(fake, reply):
    # catches: a malformed answer being accepted or raising a bare KeyError
    with pytest.raises(Failure, match=r"transcribe server at http://127.0.0.1"):
        whisper.transcribe(fake(reply).url, b"\0" * 64, cancel.Call())


def test_whisper_server_error_is_quoted_and_down_server_says_how_to_start(fake):
    # catches: the server's own error being hidden, or no start hint when it is down
    with pytest.raises(Failure, match="HTTP 500: boom"):
        whisper.transcribe(fake((500, js({"error": "boom"}))).url, b"\0" * 64, cancel.Call())
    with pytest.raises(Failure, match=r"cannot reach the transcribe server.*DOCK_TRANSCRIBE_URL"):
        whisper.transcribe(dead_url(), b"\0" * 64, cancel.Call())


def test_whisper_oversized_answer_is_refused(fake, monkeypatch):
    # catches: an unbounded read of the server's answer
    monkeypatch.setattr(whisper, "MAX_REPLY", 50)
    with pytest.raises(Failure, match="too large"):
        whisper.transcribe(fake((200, OK)).url, b"\0" * 64, cancel.Call())


# narrate

def test_speak_sends_the_request_and_returns_a_wav(fake):
    # catches: a wrong body shape (speed, lang, voice) or PCM returned without a WAV header
    f = fake((200, speech(2400)))
    data = narrate.speak(f.url, "Hola", "ef_dora", "es", cancel.Call(), label="segment 3", speed=1.2)
    path, ctype, body = f.requests[0]
    assert (path, ctype) == ("/speak", "application/json")
    assert json.loads(body) == {"text": "Hola", "voice": "ef_dora", "speed": 1.2, "lang": "es"}
    with wave.open(io.BytesIO(data)) as w:
        assert (w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()) == (1, 2, 24000, 2400)


def test_a_timeout_is_retried_once_and_can_succeed(fake, monkeypatch):
    # catches: no retry after a timeout
    monkeypatch.setattr(narrate, "TIMEOUT", 0.2)
    f = fake((200, None), (200, speech()))
    assert narrate.speak(f.url, "Hola", "ef_dora", "es", cancel.Call(), label="segment 3")
    assert len(f.requests) == 2


def test_the_retry_waits_two_seconds_first(fake, monkeypatch, no_wait):
    # catches: an instant retry against a server that has just stalled
    monkeypatch.setattr(narrate, "TIMEOUT", 0.2)
    assert narrate.speak(fake((200, None), (200, speech())).url, "Hola", "ef_dora", "es", cancel.Call(), label="segment 3")
    assert no_wait == [2.0]


def test_the_wait_before_a_retry_ends_at_once_on_a_cancel():
    # catches: a cancel waiting out the 2 seconds
    threading.Timer(0.1, cancel.cancelled.set).start()
    began = time.monotonic()
    with pytest.raises(cancel.Cancelled):
        REAL_PAUSE(cancel.Call(), 5.0)
    assert time.monotonic() - began < 1.0


def test_a_second_failure_names_the_segment(fake, monkeypatch):
    # catches: more than one retry, or an error that does not say which segment failed
    monkeypatch.setattr(narrate, "TIMEOUT", 0.2)
    f = fake((200, None))
    with pytest.raises(Failure, match=r"segment 7.*timed out"):
        narrate.speak(f.url, "Hola", "ef_dora", "es", cancel.Call(), label="segment 7")
    assert len(f.requests) == 2


def test_a_down_server_is_retried_then_named_with_the_start_hint():
    # catches: a connection error that is not retried or loses the start hint
    with pytest.raises(Failure, match=r"segment 2.*cannot reach the narrate server.*DOCK_NARRATE_URL"):
        narrate.speak(dead_url(), "Hola", "ef_dora", "es", cancel.Call(), label="segment 2")


def test_a_4xx_is_not_retried_and_its_message_is_reported(fake):
    # catches: retrying a request the server will always refuse, or hiding why it was refused
    f = fake((400, js({"error": "voice for lang es must be one of ef_dora, em_alex"})))
    with pytest.raises(Failure, match=r"segment 4.*voice for lang es must be one of"):
        narrate.speak(f.url, "Hola", "af_heart", "es", cancel.Call(), label="segment 4")
    assert len(f.requests) == 1


def test_narrate_oversized_answer_is_refused(fake, monkeypatch):
    # catches: an unbounded read of the audio
    monkeypatch.setattr(narrate, "MAX_REPLY", 50)
    with pytest.raises(Failure, match="too large"):
        narrate.speak(fake((200, speech())).url, "Hola", "ef_dora", "es", cancel.Call(), label="segment 1")
