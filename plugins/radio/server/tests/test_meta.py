import socket
import time

import pytest

import meta

pytestmark = pytest.mark.usefixtures("net")  # no test may reach the real network


def block(text):
    raw = text.encode()
    n = -(-len(raw) // 16)
    return bytes([n]) + raw.ljust(n * 16, b"\0")


def head(metaint=16):
    h = b"HTTP/1.0 200 OK\r\nContent-Type: audio/mpeg\r\n"
    if metaint is not None:
        h += b"icy-metaint: %d\r\n" % metaint
    return h + b"\r\n"


def test_title_is_read_after_the_metaint_audio_bytes(serve):
    s = serve(head(16), b"A" * 16 + block("StreamTitle='Artist - Song';StreamUrl='';") + b"B" * 50)
    assert meta.title(s.url) == "Artist - Song"
    assert "Icy-MetaData: 1" in s.requests[0]


def test_title_keeps_an_apostrophe_and_is_cleaned(serve):
    s = serve(head(8), b"A" * 8 + block("StreamTitle='Don't \x1b[31mStop\x1b[0m';"))
    assert meta.title(s.url) == "Don't Stop"


NOTHING = [
    (head(None), b"A" * 100),  # no icy-metaint header
    (head(16), b"A" * 16 + b"\0" + b"A" * 20),  # empty metadata block
    (head(16), b"A" * 16 + block("StreamUrl='x';")),  # no StreamTitle
    (head(16), b"A" * 10),  # stream ends early
    (head(70000), b"A" * 100),  # metaint beyond the read cap
    (head(16).replace(b"16", b"abc"), b"A" * 40),  # junk metaint
    (b"garbage\r\n\r\n", b"x"),
]


def test_title_is_none_when_there_is_nothing_to_read(serve):
    for h, body in NOTHING:
        assert meta.title(serve(h, body).url) is None, h


def test_title_is_none_for_a_slow_server_within_the_time_limit(serve):
    s = serve(head(16), (b"A" * 16 + block("StreamTitle='Slow';")), drip=1)
    t0 = time.time()
    assert meta.title(s.url, timeout=2) is None
    assert time.time() - t0 < 3


def test_title_is_none_when_nothing_listens(net):
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    net.port = sock.getsockname()[1]
    sock.close()
    assert meta.title("http://radio.example/x") is None


def test_title_does_not_follow_redirects(serve):
    s = serve(b"HTTP/1.0 302 Found\r\nLocation: http://radio.example/other\r\n\r\n", b"")
    assert meta.title(s.url) is None
    assert s.connections == 1


def test_title_makes_no_connection_to_a_host_that_resolves_to_a_private_address(serve, net):
    s = serve(head(16), b"A" * 16 + block("StreamTitle='Secret';"))
    net.dns["evil.example"] = ["127.0.0.1"]
    assert meta.title("http://evil.example/stream") is None
    assert s.connections == 0 and net.connected == []


def test_title_connects_to_the_vetted_address_and_sends_the_original_host(serve, net):
    s = serve(head(16), b"A" * 16 + block("StreamTitle='Song';"))
    assert meta.title("http://radio.example:8000/stream?x=1") == "Song"
    assert net.connected == [("93.184.216.34", 8000)]  # no second lookup: the vetted address itself
    assert "GET /stream?x=1 HTTP/1.1" in s.requests[0]
    assert "Host: radio.example:8000" in s.requests[0]


def test_title_is_cut_off_for_a_server_that_drips_its_headers(serve):
    s = serve(head(16), b"", drip_head=1)
    t0 = time.monotonic()
    assert meta.title(s.url, timeout=1.5) is None
    assert time.monotonic() - t0 < 3


def test_title_is_read_from_a_shoutcast_v1_reply(serve):
    s = serve(b"ICY 200 OK\r\nicy-name: x\r\nicy-metaint:8\r\n\r\n", b"A" * 8 + block("StreamTitle='Old School';"))
    assert meta.title(s.url) == "Old School"
