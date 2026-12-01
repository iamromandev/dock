import ipaddress
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import urls
from conftest import PUBLIC

pytestmark = pytest.mark.usefixtures("net")  # no test may reach the real network


def resolver(mapping):
    """A getaddrinfo stand-in: host -> list of address strings (a host may be an IP literal)."""

    def resolve(host, port, *args, **kwargs):
        addrs = mapping.get(host)
        if addrs is None:
            try:
                ipaddress.ip_address(host)
            except ValueError:
                raise OSError("unknown host") from None
            addrs = [host]
        return [(10 if ":" in a else 2, 1, 6, "", (a, port or 0)) for a in addrs]

    return resolve


class Redirects(BaseHTTPRequestHandler):
    """Routes: /a -> /b (relative) -> /ok; /loop -> /loop; /to-private -> http://127.0.0.1/; the keys of LOCATIONS
    redirect to their value; /nohead answers 405 to HEAD; /ok is 200."""

    seen = []
    LOCATIONS = {
        "/space": "http://radio.example/a b",
        "/tab": "/x\ty",
        "/cross-scheme": "ftp://radio.example/a b",  # urljoin gives this raw string back
        "/fragment": "http://radio.example/x#@127.0.0.1/",
        "/file": "file:///etc/passwd",
        "/creds": "http://u:p@radio.example/",
    }

    def log_message(self, format, *args):
        pass

    def _answer(self):
        type(self).seen.append((self.command, self.path, self.headers.get("Range")))
        if self.command == "HEAD" and self.path == "/nohead":
            self.send_response(405)
        elif self.path == "/a":
            self.send_response(302)
            self.send_header("Location", "/b")
        elif self.path == "/b":
            self.send_response(301)
            self.send_header("Location", "/ok")
        elif self.path == "/loop":
            self.send_response(302)
            self.send_header("Location", "/loop")
        elif self.path in self.LOCATIONS:
            self.send_response(302)
            self.send_header("Location", self.LOCATIONS[self.path])
        elif self.path == "/to-private":
            self.send_response(302)
            self.send_header("Location", "http://127.0.0.1/secret")
        else:
            self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    do_HEAD = do_GET = _answer


@pytest.fixture
def web(net):
    Redirects.seen = []
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Redirects)
    net.port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield httpd
    httpd.shutdown()
    httpd.server_close()


def run(web, url):
    """Check `url`; "radio.example" is a fake public name and every connection goes to the local server."""
    return urls.check(url)


BAD_SHAPES = [
    ("ftp://radio.example/x", "http"),
    ("file:///etc/passwd", "http"),
    ("http://user:pw@radio.example/x", "user"),
    ("http://user@radio.example/x", "user"),
    ("http:///x", "host"),
    ("http://radio.example/" + "a" * 2000, "long"),
    ("", "http"),
    ("http://example.com#@127.0.0.1/x", "must not contain"),  # a parser differential: ffplay may read host 127.0.0.1
    ("http://example.com\\@127.0.0.1/x", "must not contain"),
    ("http://radio.example/x#frag", "must not contain"),
    ("http://radio.example/a b", "must not contain"),
    ("http://radio.example/a\tb", "must not contain"),
    ("http://radio.example/a\nb", "must not contain"),
    ("http://radio.example/a\x7fb", "must not contain"),
    ("http://radio.example:0/x", "port"),
    ("http://radio.example:99999/x", "valid"),
]


def test_check_rejects_bad_shapes_before_any_dns():
    def boom(*a, **k):
        raise AssertionError("resolver must not be called")

    for url, word in BAD_SHAPES:
        with pytest.raises(ValueError, match=word):
            urls.check(url, resolve=boom)


NON_PUBLIC = ["127.0.0.1", "10.0.0.5", "192.168.1.1", "172.16.0.1", "169.254.169.254", "0.0.0.0", "224.0.0.1",
     "240.0.0.1", "100.64.0.1", "::1", "fe80::1", "fc00::1", "ff02::1", "::", "::ffff:127.0.0.1", "::ffff:10.1.2.3",
     "64:ff9b::7f00:1", "64:ff9b::a00:1", "2002:7f00:1::", "2002:a00:1::", "2001:0:4136:e378:8000:63bf:3fff:fdd2"]


def test_check_refuses_non_public_addresses():
    for addr in NON_PUBLIC:
        with pytest.raises(ValueError, match="not a public"):
            urls.check("http://radio.example/s", resolve=resolver({"radio.example": [addr]}))


def test_check_refuses_when_any_address_is_private():
    with pytest.raises(ValueError, match="not a public"):
        urls.check("http://radio.example/s", resolve=resolver({"radio.example": [PUBLIC, "10.0.0.1"]}))


def test_check_refuses_ip_literals_and_unknown_hosts():
    with pytest.raises(ValueError, match="not a public"):
        urls.check("http://127.0.0.1:8080/s", resolve=resolver({}))
    with pytest.raises(ValueError, match="not a public"):
        urls.check("http://[::1]/s", resolve=resolver({}))
    with pytest.raises(ValueError, match="resolve"):
        urls.check("http://nope.example/s", resolve=resolver({}))


def test_check_returns_the_final_url_after_relative_redirects(web):
    assert run(web, "http://radio.example/a") == "http://radio.example/ok"
    assert [s[0] for s in Redirects.seen] == ["HEAD", "HEAD", "HEAD"]


def test_check_uses_a_ranged_get_when_head_is_refused(web):
    assert run(web, "http://radio.example/nohead") == "http://radio.example/nohead"
    assert Redirects.seen == [("HEAD", "/nohead", None), ("GET", "/nohead", "bytes=0-0")]


def test_check_gives_up_after_five_redirects(web):
    with pytest.raises(ValueError, match="redirect"):
        run(web, "http://radio.example/loop")
    assert len(Redirects.seen) == 6  # the first request plus five hops


def test_check_vets_every_hop(web):
    # the redirect target is a private IP literal: refused although the first hop was public
    with pytest.raises(ValueError, match="not a public"):
        run(web, "http://radio.example/to-private")


def test_check_reports_an_unreachable_server(net):
    net.port = None  # connections are refused
    with pytest.raises(ValueError, match="reach"):
        urls.check("http://radio.example/s")


def test_check_refuses_redirect_locations_with_unsafe_characters_and_schemes(web):
    for path, word in [("/space", "must not contain"), ("/tab", "must not contain"),
                       ("/cross-scheme", "must not contain"), ("/fragment", "must not contain"),
                       ("/file", "http"), ("/creds", "user")]:
        Redirects.seen = []
        with pytest.raises(ValueError, match=word):
            run(web, "http://radio.example" + path)
        assert len(Redirects.seen) == 1, path  # the bad target was never requested


def test_check_returns_the_canonical_rebuild_of_the_vetted_parts(web, net):
    net.dns["xn--rdio-loa.example"] = [PUBLIC]
    net.dns["2606:4700::1111"] = ["2606:4700::1111"]
    for url, want in [
        ("HTTP://RADIO.Example/ok?q=1", "http://radio.example/ok?q=1"),
        ("http://radio.example", "http://radio.example/"),
        ("http://radio.example:8000/ok", "http://radio.example:8000/ok"),
        ("http://r\u00e4dio.example/ok", "http://xn--rdio-loa.example/ok"),  # IDN host as punycode
        ("http://radio.example/caf\u00e9", "http://radio.example/caf%C3%A9"),
    ]:
        assert run(web, url) == want, url
    # an IPv6 literal is bracketed again, and the connection goes to the vetted address
    assert run(web, "http://[2606:4700:0:0::1111]:8080/ok") == "http://[2606:4700::1111]:8080/ok"
    assert net.connected[-1] == ("2606:4700::1111", 8080)


def test_check_cuts_off_a_server_that_drips_its_headers(serve, monkeypatch):
    monkeypatch.setattr(urls, "TOTAL", 1.5)
    serve(b"HTTP/1.0 200 OK\r\nX-Pad: 0123456789\r\n\r\n", b"", drip_head=1)
    t0 = time.monotonic()
    with pytest.raises(ValueError, match="reach"):
        urls.check("http://radio.example/stream")
    assert time.monotonic() - t0 < 3


def test_check_bounds_name_resolution_by_the_total_deadline(monkeypatch):
    monkeypatch.setattr(urls, "TOTAL", 0.5)

    def slow(host, port, *args, **kwargs):
        time.sleep(2)
        raise OSError("late")

    t0 = time.monotonic()
    with pytest.raises(ValueError, match="resolve"):
        urls.check("http://radio.example/s", resolve=slow)
    assert time.monotonic() - t0 < 1.5


def test_check_treats_a_shoutcast_v1_reply_as_reachable(serve):
    serve(b"ICY 200 OK\r\nicy-name: x\r\n\r\n", b"")
    assert urls.check("http://radio.example/stream") == "http://radio.example/stream"
