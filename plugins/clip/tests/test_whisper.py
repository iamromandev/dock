"""clients.whisper against a local fake server. Copied from plugins/dub (plugins cannot import each other)."""

import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from clients import whisper
from plugkit import cancel
from plugkit.cancel import Failure


class Fake:
    """A local HTTP server answering every POST with (status, body bytes); `requests` records (path, content type, body)."""

    def __init__(self, status, data):
        self.requests = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                outer.requests.append((self.path, self.headers.get("Content-Type"), body))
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


@pytest.fixture
def fake():
    made = []

    def make(status, data):
        made.append(Fake(status, data))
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


OK = js({"language": "en", "segments": [{"start": 0.5, "end": 2, "text": " Hello   there "}]})


def test_posts_the_pcm_with_the_language_and_reads_segments(fake):
    # catches: a wrong path, query or content type, or segments not parsed into (start, end, text)
    f = fake(200, OK)
    assert whisper.transcribe(f.url, b"\0" * 64000, cancel.Call(), "en") == ("en", [(0.5, 2.0, "Hello there")])
    assert f.requests == [("/transcribe?language=en", "application/octet-stream", b"\0" * 64000)]


@pytest.mark.parametrize("reply", [
    (200, js({"language": "en", "segments": [{"start": 2, "end": 1, "text": "x"}]})),
    (200, b"not json"),
    (200, js({"segments": []})),
])
def test_broken_answers_fail_naming_the_server(fake, reply):
    # catches: a malformed answer being accepted or raising a bare KeyError
    with pytest.raises(Failure, match=r"transcribe server at http://127.0.0.1"):
        whisper.transcribe(fake(*reply).url, b"\0" * 64, cancel.Call())


def test_server_error_is_quoted_and_down_server_says_how_to_start(fake):
    # catches: the server's own error being hidden, or no start hint when it is down
    with pytest.raises(Failure, match="HTTP 500: boom"):
        whisper.transcribe(fake(500, js({"error": "boom"})).url, b"\0" * 64, cancel.Call())
    with pytest.raises(Failure, match=r"cannot reach the transcribe server.*DOCK_TRANSCRIBE_URL"):
        whisper.transcribe(dead_url(), b"\0" * 64, cancel.Call())
