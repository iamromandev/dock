import io
import threading
import time
import wave

import pytest
from PIL import Image

from clients import client
from plugkit.cancel import Cancelled, Failure


class Call:
    def __init__(self):
        self.lock = threading.RLock()
        self.flag = False
        self.stopped = False

    def cancelled(self):
        return self.flag

    def register(self, sock):
        pass

    def track(self, proc):
        pass


def wav(count):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\x00\x00" * count * 640)
    return buf.getvalue()


def jpegs(n):
    out = []
    for _ in range(n):
        buf = io.BytesIO()
        Image.new("RGB", (32, 24), "red").save(buf, "JPEG")
        out.append(buf.getvalue())
    return out


def test_sync_returns_found_flags_and_frames_of_the_same_count(servers):
    # catches: found flags or frames dropped on the way back
    s = servers(miss={(1, 1)})
    found, frames = client.sync(s.url, 25, wav(3), jpegs(3), Call())
    assert (found, len(frames)) == ([True, False, True], 3)
    assert s.requests == [(25.0, 3, 3 * 640)]


def test_busy_server_is_waited_for_before_the_body_is_sent(servers, monkeypatch):
    # catches: a big upload started against a busy server (it cannot answer a 503 while the client is still sending)
    monkeypatch.setattr(client, "BACKOFF", 0.01)
    s = servers(busy=3)
    assert client.sync(s.url, 25, wav(1), jpegs(1), Call())[0] == [True]
    assert (s.polls, s.calls) == (4, 1)


def test_a_503_after_the_health_check_is_still_asked_again(servers, monkeypatch):
    # catches: a 503 reported as a failure while the server is just working on something else
    monkeypatch.setattr(client, "BACKOFF", 0.01)
    s = servers(post_busy=2)
    assert client.sync(s.url, 25, wav(1), jpegs(1), Call())[0] == [True]
    assert s.calls == 3


class UnreadingServer:
    """Answers the first `refuse` POSTs 503 at once without reading the body and closes (so a client still sending
    gets a broken pipe or a reset), then reads and answers properly. /health always says idle."""

    def __init__(self, refuse):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        from clients import wire

        self.posts = 0
        outer = self

        class H(BaseHTTPRequestHandler):
            def reply(self, status, ctype, data):
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                self.reply(200, "application/json", b'{"ok": true, "busy": false}')

            def do_POST(self):
                outer.posts += 1
                if outer.posts <= refuse:
                    return self.reply(503, "application/json", b'{"error": "busy"}')
                req = wire.unpack_request(self.rfile.read(int(self.headers["Content-Length"])))
                self.reply(200, "application/x-tar", wire.pack_response([True] * len(req.frames), req.frames))

            def log_message(self, format, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(
            target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
        ).start()


def test_a_send_error_while_uploading_to_a_server_that_refuses_is_retried(monkeypatch):
    # catches: a 503 sent before the body is read turning into "stopped answering" (broken pipe) instead of a retry
    monkeypatch.setattr(client, "BACKOFF", 0.01)
    s = UnreadingServer(refuse=2)
    try:
        frames = [
            bytes(range(256)) * 40_000 for _ in range(3)
        ]  # 3 x 10 MB: more than the socket buffers hold
        found, out = client.sync(s.url, 25, wav(3), frames, Call())
    finally:
        s.server.shutdown()
        s.server.server_close()
    assert (found, out == frames, s.posts) == ([True] * 3, True, 3)


def test_pad_goes_to_the_server_in_the_request(servers):
    # catches: the edge audio sent but not declared, so the server aligns features to the wrong frames
    s = servers()
    client.sync(s.url, 25, wav(5), jpegs(3), Call(), pad=(640, 640))
    assert (s.pads, s.requests[0][2]) == ([(640, 640)], 3 * 640)


def test_busy_for_longer_than_the_timeout_fails(servers, monkeypatch):
    monkeypatch.setattr(client, "BACKOFF", 0.01)
    monkeypatch.setattr(client, "TIMEOUT", 0.2)
    s = servers(busy=10_000)
    with pytest.raises(Failure, match="HTTP 503"):
        client.sync(s.url, 25, wav(1), jpegs(1), Call())


def test_server_error_quotes_its_message(servers):
    # catches: a bare "failed" with the cause thrown away
    s = servers(fail_from=1)
    with pytest.raises(Failure, match="HTTP 500: engine broke"):
        client.sync(s.url, 25, wav(1), jpegs(1), Call())


def test_unreachable_server_names_the_variable():
    # catches: an error that does not say how to fix it (spec: the error names DOCK_LIPSYNC_URL)
    with pytest.raises(Failure, match="DOCK_LIPSYNC_URL"):
        client.sync("http://127.0.0.1:9", 25, wav(1), jpegs(1), Call())


def test_cancel_while_the_server_is_busy_ends_the_wait_at_once(servers):
    # catches: a cancel that waits out the backoff or the whole timeout
    s = servers(busy=10_000)
    call = Call()
    threading.Timer(0.3, lambda: setattr(call, "flag", True)).start()
    started = time.monotonic()
    with pytest.raises(Cancelled):
        client.sync(s.url, 25, wav(1), jpegs(1), call)
    assert time.monotonic() - started < 3
