import http.client
import io
import json
import socket
import threading
import wave

import pytest
from PIL import Image

import serve
import wire


def jpeg(color, size=(32, 24)):
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "JPEG", quality=95)
    return buf.getvalue()


def wav(count, fps=25):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\x00\x00" * (count * 16000 // fps))
    return buf.getvalue()


def body(frames, fps=25):
    return wire.pack_request(fps, wav(len(frames), fps), frames)


class FakeEngine:
    """Paints every frame white and says a face was found in all but the frames listed in `miss`."""

    name = "fake"

    def __init__(self, miss=(), fail=False, gate=None):
        self.miss, self.fail, self.gate = miss, fail, gate
        self.seen = []
        self.entered = threading.Event()

    def sync(self, frames, audio16k, fps, pad=(0, 0)):
        self.seen.append((len(frames), len(audio16k), fps, pad))
        self.entered.set()
        if self.gate:
            self.gate.wait(10)
        if self.fail:
            raise RuntimeError("model exploded\nwith a newline")
        out = []
        for i, raw in enumerate(frames):
            size = Image.open(io.BytesIO(raw)).size
            out.append(None if i in self.miss else jpeg("white", size))
        return out


@pytest.fixture
def server():
    made = []

    def start(engine=None):
        s = serve.make_server(0, engine or FakeEngine())
        threading.Thread(target=s.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        made.append(s)
        return s

    yield start
    for s in made:
        s.shutdown()
        s.server_close()


def call(s, method="POST", path="/sync", data=None, headers=None):
    c = http.client.HTTPConnection("127.0.0.1", s.server_port, timeout=15)
    c.request(method, path, data, headers or {"Content-Type": "application/x-tar"})
    r = c.getresponse()
    out = r.status, r.read()
    c.close()
    return out


def test_sync_returns_the_frames_in_order_and_unchanged_ones_byte_identical(server):
    # catches: frames of a no-face chunk re-encoded or reordered; found flags misaligned
    s = server(FakeEngine(miss=(1,)))
    frames = [jpeg("red"), jpeg("green"), jpeg("blue")]
    status, data = call(s, data=body(frames))
    found, out = wire.unpack_response(data)
    assert (status, found) == (200, [True, False, True])
    assert out[1] == frames[1]
    assert Image.open(io.BytesIO(out[0])).getpixel((5, 5)) == (255, 255, 255)
    assert s.RequestHandlerClass.engine.seen == [(3, 3 * 640 * 2, 25.0, (0, 0))]


def test_health_names_the_engine(server):
    status, data = call(server(), "GET", "/health", headers={})
    assert (status, json.loads(data)) == (200, {"ok": True, "engine": "fake", "busy": False})


def test_foreign_host_is_403_and_only_get_and_post_are_allowed(server):
    # catches: DNS-rebinding access and verbs other than the two used
    s = server()
    assert call(s, "GET", "/health", headers={"Host": "evil.example"})[0] == 403
    assert call(s, "PUT", "/sync", b"x")[0] == 405


def test_wrong_content_type_is_415_and_oversized_body_is_413(server):
    # catches: a body read before its type and size are checked
    s = server()
    assert call(s, data=b"x", headers={"Content-Type": "image/png"})[0] == 415
    c = http.client.HTTPConnection("127.0.0.1", s.server_port, timeout=15)
    c.putrequest("POST", "/sync")
    c.putheader("Content-Type", "application/x-tar")
    c.putheader("Content-Length", str(wire.MAX_BODY + 1))
    c.endheaders()  # no body is sent: the answer must come from the header alone
    assert c.getresponse().status == 413
    c.close()


def test_second_request_while_busy_is_503_and_the_slot_frees_after(server):
    # catches: two jobs on the shared model at once, or a slot never released
    gate = threading.Event()
    engine = FakeEngine(gate=gate)
    s = server(engine)
    first = []
    t = threading.Thread(target=lambda: first.append(call(s, data=body([jpeg("red")]))))
    t.start()
    assert engine.entered.wait(10)
    assert json.loads(call(s, "GET", "/health", headers={})[1])["busy"] is True
    assert call(s, data=body([jpeg("red")]))[0] == 503
    gate.set()
    t.join(10)
    assert first[0][0] == 200
    assert call(s, data=body([jpeg("red")]))[0] == 200


def test_engine_failure_is_a_single_line_500_and_frees_the_slot(server):
    # catches: a traceback or newline in the error, a stuck busy lock after a failure
    s = server(FakeEngine(fail=True))
    status, data = call(s, data=body([jpeg("red")]))
    assert status == 500 and "\n" not in json.loads(data)["error"]
    assert call(s, data=body([jpeg("red")]))[0] == 500


@pytest.mark.parametrize(
    "frames",
    [[jpeg("red"), jpeg("red", (16, 12))], [b"not a jpeg"], [jpeg("red", (4097, 8))]],
    ids=["sizes differ", "not a jpeg", "over 4096 px"],
)
def test_bad_frames_are_400(server, frames):
    # catches: an undecodable, oversized or mixed-size frame reaching the model
    assert call(server(), data=body(frames))[0] == 400


def test_garbage_body_is_400(server):
    assert call(server(), data=b"junk")[0] == 400


def test_server_binds_loopback_only(server):
    assert server().server_address[0] == "127.0.0.1"


def test_a_refusal_is_sent_only_after_the_whole_body_is_read(server):
    # catches: a 503 or 415 sent while the client is still uploading: it gets a broken pipe, never the answer
    gate = threading.Event()
    engine = FakeEngine(gate=gate)
    s = server(engine)
    t = threading.Thread(target=lambda: call(s, data=body([jpeg("red")])))
    t.start()
    assert engine.entered.wait(10)
    big = b"\0" * 20_000_000
    try:
        assert call(s, data=big)[0] == 503
        assert call(s, data=big, headers={"Content-Type": "image/png"})[0] == 415
    finally:
        gate.set()
        t.join(10)


def test_content_length_that_is_not_a_plain_number_of_at_most_12_digits_is_400(server):
    # catches: int() raising on a header of thousands of digits (a 500 and a traceback), or a negative length
    s = server()
    for value in ("9" * 5000, "-5", "1" + "0" * 12):
        c = http.client.HTTPConnection("127.0.0.1", s.server_port, timeout=15)
        c.putrequest("POST", "/sync")
        c.putheader("Content-Type", "application/x-tar")
        c.putheader("Content-Length", value)
        c.endheaders()
        assert c.getresponse().status == 400
        c.close()


def test_a_slow_upload_is_cut_off_at_the_deadline_and_frees_the_slot(server, monkeypatch):
    # catches: a client sending a byte a minute holding the one busy slot for ever
    monkeypatch.setattr(serve, "UPLOAD_DEADLINE", 0.4)
    s = server()
    raw = socket.create_connection(("127.0.0.1", s.server_port), timeout=10)
    raw.sendall(
        b"POST /sync HTTP/1.1\r\nHost: localhost\r\nContent-Type: application/x-tar\r\nContent-Length: 1000\r\n\r\nabc"
    )
    assert raw.recv(10) == b""  # the server hung up: no answer, no slot held
    raw.close()
    assert call(s, data=body([jpeg("red")]))[0] == 200


def test_a_request_over_the_pixel_budget_is_400_with_the_reason(server, monkeypatch):
    # catches: a request of many big frames decoded into memory it cannot hold
    monkeypatch.setattr(wire, "MAX_PIXELS", 1000)
    status, data = call(server(), data=body([jpeg("red"), jpeg("red")]))  # 2 x 32 x 24 = 1536 px
    assert status == 400 and "pixels" in json.loads(data)["error"]


def test_an_answer_over_the_reply_limit_is_a_500_not_a_giant_body(server, monkeypatch):
    # catches: an answer the plugin will refuse to read being sent anyway
    monkeypatch.setattr(wire, "MAX_REPLY", 100)
    status, data = call(server(), data=body([jpeg("red")]))
    assert status == 500 and "too large" in json.loads(data)["error"]
