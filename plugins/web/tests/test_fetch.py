"""fetch against local stand-in servers: redirects, DNS pinning, limits, content types and charsets."""

import gzip
import shutil
import socket
import ssl
import subprocess
import threading
import time
import zlib

import pytest
from conftest import reply
from net import address, fetch as fetch_mod
from net.fetch import fetch, settings
from plugkit.cancel import Call, Cancelled, Failure
from text.decode import decode

PUBLIC = "93.184.216.34"
HTML = b"<html><body><p>hello</p></body></html>"
MB = 1 << 20


def get(url, **kw):
    kw.setdefault("allow_private", True)
    kw.setdefault("max_bytes", MB)
    kw.setdefault("timeout", 10)
    return fetch(url, Call(), **kw)


def page_route(body=HTML, **kw):
    return lambda h: reply(h, body=body, **kw)


def redirect_to(location, status=302):
    return lambda h: reply(h, status, b"", headers={"Location": location})


def chain(site_port, hops):
    """/r0 -> /r1 -> ... -> /r<hops> (the page): `hops` redirects."""
    routes = {f"/r{i}": redirect_to(f"http://127.0.0.1:{site_port}/r{i + 1}") for i in range(hops)}
    routes[f"/r{hops}"] = page_route()
    return routes


def test_fetches_a_page(serve):
    site = serve({"/p": page_route(headers={"X-A": "1"})})
    page = get(site.url("/p"))
    assert (page.final_url, page.content_type, page.charset, page.body) == (site.url("/p"), "text/html", "utf-8", HTML)
    site.routes["/x"] = page_route(ctype="application/xhtml+xml")
    assert get(site.url("/x")).content_type == "application/xhtml+xml"


# bug caught: an off-by-one in the hop count (4 or 6 allowed instead of 5)
def test_five_redirects_are_followed_and_six_are_not(serve):
    site = serve({})
    site.routes.update(chain(site.port, 5))
    assert get(site.url("/r0")).final_url == site.url("/r5")
    site.routes.update(chain(site.port, 6))
    with pytest.raises(Failure, match=r"web: too many redirects"):
        get(site.url("/r0"))


# bug caught: a protocol-relative or blank Location is mishandled (wrong host, or a crash instead of a clear error)
def test_relative_redirect_forms_are_resolved(serve):
    site = serve({"/a": redirect_to("/b/c?x=1", 301), "/b/c": page_route()})
    site.routes["/p"] = redirect_to(f"//127.0.0.1:{site.port}/b/c?x=1")
    site.routes["/blank"] = redirect_to("   ")
    assert get(site.url("/a")).final_url == site.url("/b/c?x=1")
    assert get(site.url("/p")).final_url == site.url("/b/c?x=1")
    with pytest.raises(Failure, match=r"^web: (too many redirects|the server answered 302)"):  # http.client drops a blank header
        get(site.url("/blank"))


# bug caught: a redirect to file: (or another scheme) is handed to the connector
@pytest.mark.parametrize("target", ["file:///etc/passwd", "ftp://example.com/x"])
def test_redirect_to_another_scheme_is_refused(serve, target):
    site = serve({"/a": redirect_to(target)})
    with pytest.raises(Failure, match=r"only http\(s\)"):
        get(site.url("/a"))


def fake_dns(monkeypatch, table):
    """getaddrinfo answers from table (host -> list of ips, or a callable counting its calls); returns the call list."""
    calls = []
    real = socket.getaddrinfo

    def getaddrinfo(host, port, *a, **k):
        if host not in table:  # an IP literal, as the real create_connection asks for
            return real(host, port, *a, **k)
        calls.append(host)
        ips = table[host]
        ips = ips(len(calls)) if callable(ips) else ips
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port)) for ip in ips]

    monkeypatch.setattr(address.socket, "getaddrinfo", getaddrinfo)
    return calls


def redirect_connections(monkeypatch, port):
    """create_connection records the address asked for and connects to the local server instead."""
    seen = []
    real = socket.create_connection

    def create_connection(addr, *a, **k):
        seen.append(addr)
        return real(("127.0.0.1", port), *a, **k)

    monkeypatch.setattr(fetch_mod.socket, "create_connection", create_connection)
    return seen


# bug caught: the address check is skipped when allow_private is off
def test_a_host_that_resolves_to_loopback_is_refused(serve, monkeypatch):
    site = serve({"/": page_route()})
    fake_dns(monkeypatch, {"evil.test": ["127.0.0.1"]})
    with pytest.raises(Failure, match=r"web: evil.test is a private address"):
        get("http://evil.test/", allow_private=False)
    assert site.hits == []


# bug caught: only the first hop is checked, so a public page can redirect into the private network
def test_every_redirect_hop_is_checked_again(serve, monkeypatch):
    site = serve({"/": redirect_to("http://internal.test/admin")})
    fake_dns(monkeypatch, {"public.test": [PUBLIC], "internal.test": ["10.0.0.1"]})
    seen = redirect_connections(monkeypatch, site.port)
    with pytest.raises(Failure, match=r"web: internal.test is a private address"):
        get("http://public.test/", allow_private=False)
    assert seen == [(PUBLIC, 80)]


# bug caught: the host is resolved again after the check (DNS rebinding), so the connection goes to another address
def test_connection_is_pinned_to_the_checked_ip(serve, monkeypatch):
    site = serve({"/": page_route()})
    calls = fake_dns(monkeypatch, {"rebind.test": lambda n: [PUBLIC] if n == 1 else ["127.0.0.1"]})
    seen = redirect_connections(monkeypatch, site.port)
    page = get("http://rebind.test/", allow_private=False)
    assert page.body == HTML
    assert seen == [(PUBLIC, 80)] and calls == ["rebind.test"]


def test_host_header_names_the_host_not_the_ip(serve, monkeypatch):
    seen_headers = {}

    def route(h):
        seen_headers.update(h.headers)
        reply(h, body=HTML)

    site = serve({"/": route})
    fake_dns(monkeypatch, {"named.test": [PUBLIC]})
    redirect_connections(monkeypatch, site.port)
    get("http://named.test:8080/", allow_private=False)
    assert seen_headers["Host"] == "named.test:8080"
    assert seen_headers["User-Agent"] == "dock-web/0.1" and seen_headers["Accept-Encoding"] == "gzip, deflate"


# bug caught: a 404 or a PDF is passed on to the extractor
def test_404_and_non_html_types_are_refused_with_a_reason(serve):
    site = serve({"/f.pdf": page_route(b"%PDF-1.4", ctype="application/pdf")})
    with pytest.raises(Failure, match=r"web: the server answered 404"):
        get(site.url("/missing"))
    with pytest.raises(Failure, match=r"application/pdf.*use dm to download it"):
        get(site.url("/f.pdf"))


# bug caught: the size limit applies only to a declared length, or only to the compressed bytes
def test_body_over_the_limit_is_refused_with_and_without_a_length(serve):
    big = b"<p>" + b"x" * 5000
    site = serve({"/len": page_route(big), "/nolen": lambda h: reply(h, body=big, length=False)})
    with pytest.raises(Failure, match=r"DOCK_WEB_MAX_BYTES=1000"):
        get(site.url("/len"), max_bytes=1000)
    with pytest.raises(Failure, match=r"DOCK_WEB_MAX_BYTES=1000"):
        get(site.url("/nolen"), max_bytes=1000)


def test_gzip_bomb_is_stopped_while_decompressing(serve):
    bomb = gzip.compress(b"<p>" + b"\0" * (50 * MB))
    assert len(bomb) < 100_000
    site = serve({"/bomb": page_route(bomb, headers={"Content-Encoding": "gzip"})})
    started = time.monotonic()
    with pytest.raises(Failure, match=r"DOCK_WEB_MAX_BYTES=1048576"):
        get(site.url("/bomb"), max_bytes=MB)
    assert time.monotonic() - started < 5


# bug caught: bytes after the first gzip member are dropped (a truncated page)
def two_members(d):
    return gzip.compress(d[:10]) + gzip.compress(d[10:])


@pytest.mark.parametrize("encoding,pack", [("gzip", gzip.compress), ("deflate", zlib.compress),
                                           ("deflate", lambda d: zlib.compress(d)[2:-4]), ("gzip", two_members)])
def test_compressed_bodies_are_decoded(serve, encoding, pack):
    site = serve({"/z": page_route(pack(HTML), headers={"Content-Encoding": encoding})})
    assert get(site.url("/z")).body == HTML


# bug caught: a server that stops answering holds the plugin forever
def test_a_stalled_server_hits_the_timeout(serve):
    site = serve({})
    site.routes["/stall"] = lambda h: site.release.wait(30)
    started = time.monotonic()
    with pytest.raises(Failure, match=r"DOCK_WEB_TIMEOUT=1"):
        get(site.url("/stall"), timeout=1)
    assert time.monotonic() - started < 4


@pytest.fixture
def raw():
    """raw(handler) -> port: a TCP server that calls handler(conn) for each connection, in its own thread."""
    socks, stop = [], threading.Event()

    def make(handler):
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen()
        srv.settimeout(0.05)
        socks.append(srv)

        def loop():
            while not stop.is_set():
                try:
                    conn, _ = srv.accept()
                except OSError:
                    continue
                threading.Thread(target=handler, args=(conn, stop), daemon=True).start()

        threading.Thread(target=loop, daemon=True).start()
        return srv.getsockname()[1]

    yield make
    stop.set()
    for srv in socks:
        srv.close()


def send_and_close(data):
    def handler(conn, stop):
        conn.recv(65536)
        conn.sendall(data)
        conn.close()

    return handler


# bug caught: the timeout is per read, so a server dripping header bytes holds the fetch for minutes
def test_a_header_drip_hits_the_overall_deadline(raw):
    def drip(conn, stop):
        conn.recv(65536)
        try:
            conn.sendall(b"HTTP/1.1 200 OK\r\n")
            for _ in range(40):
                conn.sendall(b"X")
                if stop.wait(0.25):
                    break
        except OSError:
            pass

    port = raw(drip)
    started = time.monotonic()
    with pytest.raises(Failure, match=r"DOCK_WEB_TIMEOUT=1"):
        get(f"http://127.0.0.1:{port}/", timeout=1)
    assert time.monotonic() - started < 2


# bug caught: a short body is saved as if complete; a odd Content-Length value crashes the fetch
def test_a_cut_off_body_fails_and_an_odd_length_is_ignored(raw):
    head = b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nConnection: close\r\n"
    cut = raw(send_and_close(head + b"Content-Length: 1000\r\n\r\n" + HTML))
    with pytest.raises(Failure, match=r"^web: the page was cut off"):
        get(f"http://127.0.0.1:{cut}/")
    for length in (b"\xb2", b"-5", b"0x10", b"1 2"):
        port = raw(send_and_close(head + b"Content-Length: " + length + b"\r\n\r\n" + HTML))
        try:
            page = get(f"http://127.0.0.1:{port}/")
        except Failure as e:  # a clear error is fine too, a crash is not
            assert str(e).startswith("web: "), length
        else:
            assert page.body == HTML, length


def make_cert(tmp_path):
    openssl = shutil.which("openssl")
    if openssl is None:
        pytest.skip("the openssl CLI is not installed")
    key, crt = tmp_path / "k.pem", tmp_path / "c.pem"
    subprocess.run([openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", str(key), "-out", str(crt),
                    "-days", "1", "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost,IP:127.0.0.1"],
                   check=True, capture_output=True)
    return key, crt


# bug caught: certificate verification (or the host name check) is switched off for https
def test_a_self_signed_certificate_is_refused_even_with_allow_private(raw, tmp_path):
    key, crt = make_cert(tmp_path)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(crt, key)
    served = []

    def tls(conn, stop):
        try:
            with ctx.wrap_socket(conn, server_side=True) as s:
                s.recv(65536)
                served.append(1)
                s.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nContent-Length: 2\r\n\r\nhi")
        except OSError:
            pass

    port = raw(tls)
    with pytest.raises(Failure, match=r"SSLCertVerificationError"):
        get(f"https://127.0.0.1:{port}/", allow_private=True)
    assert served == []


# bug caught: the TLS handshake is not cancellable, so a cancel waits for the whole timeout
def test_a_cancel_during_a_stalled_tls_handshake_stops_the_worker(raw):
    port = raw(lambda conn, stop: stop.wait(30))  # accepts, never speaks TLS
    call, outcome = Call(), []

    def work():
        try:
            fetch(f"https://127.0.0.1:{port}/", call, allow_private=True, max_bytes=MB, timeout=20)
        except BaseException as e:
            outcome.append(e)

    worker = threading.Thread(target=work, daemon=True)
    worker.start()
    time.sleep(0.4)
    call.stop()
    worker.join(2)
    assert not worker.is_alive()
    assert isinstance(outcome[0], Cancelled)


def test_a_slow_trickle_hits_the_overall_deadline(serve):
    def trickle(h):
        reply(h, body=b"", headers={"Content-Length": "100000"})
        for _ in range(100):
            h.wfile.write(b"x")
            h.wfile.flush()
            if site.release.wait(0.3):
                return

    site = serve({"/t": trickle})
    started = time.monotonic()
    with pytest.raises(Failure, match=r"DOCK_WEB_TIMEOUT=1"):
        get(site.url("/t"), timeout=1)
    assert time.monotonic() - started < 4


@pytest.mark.parametrize("var,value", [("DOCK_WEB_MAX_BYTES", "lots"), ("DOCK_WEB_TIMEOUT", "0"), ("DOCK_WEB_TIMEOUT", "-3"),
                                       ("DOCK_WEB_ALLOW_PRIVATE", "maybe")])
def test_a_bad_env_value_names_the_variable(monkeypatch, var, value):
    monkeypatch.setenv(var, value)
    with pytest.raises(Failure, match=var):
        settings()


def test_env_defaults_and_values(monkeypatch):
    for var in ("DOCK_WEB_MAX_BYTES", "DOCK_WEB_TIMEOUT", "DOCK_WEB_ALLOW_PRIVATE"):
        monkeypatch.delenv(var, raising=False)
    assert settings() == (False, 10485760, 20)
    monkeypatch.setenv("DOCK_WEB_ALLOW_PRIVATE", "TRUE")
    monkeypatch.setenv("DOCK_WEB_MAX_BYTES", "5")
    monkeypatch.setenv("DOCK_WEB_TIMEOUT", "3")
    assert settings() == (True, 5, 3)


# bug caught: a Latin-1 page declared only in <meta> is decoded as UTF-8 and shows replacement characters
def test_meta_declared_latin1_page_is_decoded(serve):
    body = "<html><head><meta charset=\"iso-8859-1\"></head><body><p>caf\xe9 cr\xe8me</p></body></html>".encode("latin-1")
    site = serve({"/l": page_route(body, ctype="text/html")})
    page = get(site.url("/l"))
    assert page.charset is None
    assert "café crème" in decode(page.body, page.charset)


def test_decode_order_header_then_meta_then_utf8():
    meta = b'<meta http-equiv="Content-Type" content="text/html; charset=windows-1251">'
    assert "Привет" in decode(meta + "Привет".encode("cp1251"), None)
    assert "é" in decode("é".encode("latin-1"), "latin-1")
    assert "é" in decode(meta.replace(b"1251", b"1252") + "é".encode(), "utf-8")  # the header wins over the meta
    assert "�" in decode(b"<p>\xff\xfe broken", None)
    assert "é" in decode("﻿é".encode(), "no-such-charset")


# bug caught: a charset that is a transform (hex, zlib, rot13...) or utf-7 crashes the decoder or smuggles markup
def test_hostile_charsets_fall_back_to_utf8():
    plain = "<p>caf\xe9 +AGE- ok</p>".encode()
    meta = b"<meta charset=%s>"
    for name in ("hex", "base64", "zlib", "bz2", "uu", "rot13", "undefined", "utf-7", "utf7"):
        assert decode(plain, name) == plain.decode(), name
        text = decode(meta % name.encode() + plain, None)
        assert text.endswith(plain.decode()) and "+AGE-" in text, name
