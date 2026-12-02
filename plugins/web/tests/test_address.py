"""URL checks (scheme, userinfo, normalising) and the address check that keeps the plugin off private networks."""

import socket

import pytest
from net import address
from net.address import check_url, resolve_public
from plugkit.cancel import Failure


def fake_dns(monkeypatch, *ips):
    def getaddrinfo(host, port, *args, **kwargs):
        return [(socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port)) for ip in ips]

    monkeypatch.setattr(address.socket, "getaddrinfo", getaddrinfo)


# bug caught: a range left out of the refusal list lets the plugin reach an internal service
# (a loop, not a parametrization: the tests folder has a cap on the number of tests)
def test_private_addresses_are_refused(monkeypatch):
    for ip in ["127.0.0.1", "10.0.0.1", "192.168.1.1", "169.254.169.254", "::1", "fc00::1", "::ffff:127.0.0.1", "0.0.0.0",
               "224.0.0.1", "64:ff9b::7f00:1", "2002:7f00:1::", "::ffff:7f00:1", "100.64.0.1", "fe80::1%eth0"]:
        fake_dns(monkeypatch, ip)
        with pytest.raises(Failure, match=r"web: example.com is a private address"):
            resolve_public("example.com", 80, False)


# bug caught: only the first of several A/AAAA records is checked
def test_every_address_is_checked(monkeypatch):
    fake_dns(monkeypatch, "93.184.216.34", "10.0.0.1")
    with pytest.raises(Failure, match=r"private address"):
        resolve_public("example.com", 80, False)


# bug caught: the allow-private switch is ignored (or the private address is dropped from the list)
def test_public_addresses_pass_in_order_and_allow_private_returns_the_rest(monkeypatch):
    fake_dns(monkeypatch, "93.184.216.34", "2606:2800:220:1:248:1893:25c8:1946")
    assert resolve_public("example.com", 443, False) == ["93.184.216.34", "2606:2800:220:1:248:1893:25c8:1946"]
    fake_dns(monkeypatch, "127.0.0.1")
    assert resolve_public("localhost", 80, True) == ["127.0.0.1"]


def test_unresolvable_host_fails(monkeypatch):
    def boom(*a, **k):
        raise socket.gaierror(-2, "Name or service not known")

    monkeypatch.setattr(address.socket, "getaddrinfo", boom)
    with pytest.raises(Failure, match=r"web: cannot resolve nope.invalid"):
        resolve_public("nope.invalid", 80, False)


# bug caught: another scheme (file:, ftp:, javascript:) or credentials in the URL get through
@pytest.mark.parametrize("url", ["file:///etc/passwd", "ftp://example.com/x", "javascript:alert(1)", "data:text/html,hi",
                                 "mailto:a@example.com"])
def test_other_schemes_are_refused(url):
    with pytest.raises(Failure, match=r"web: only http\(s\) URLs are supported"):
        check_url(url)


def test_userinfo_is_refused():
    with pytest.raises(Failure, match=r"user:password"):
        check_url("https://user:secret@example.com/")


@pytest.mark.parametrize("url", ["https://", "http:///path", "https://example.com:99999/"])
def test_missing_host_or_bad_port_is_refused(url):
    with pytest.raises(Failure, match=r"^web: "):
        check_url(url)


# bug caught: a bare host is rejected, or localhost:8080 is read as scheme "localhost"
def test_no_scheme_gets_https():
    assert check_url("example.com/a") == ("https", "example.com", 443, "/a")
    assert check_url("localhost:8080/x") == ("https", "localhost", 8080, "/x")


def test_url_is_normalised():
    t = check_url("HTTP://Example.COM/a b/c?q=1 2#frag")
    assert t == ("http", "example.com", 80, "/a%20b/c?q=1%202")
    assert check_url("https://example.com").path == "/"


def test_domain_becomes_punycode():
    assert check_url("https://bücher.example/ü").host == "xn--bcher-kva.example"


def test_ipv6_literal_host():
    t = check_url("http://[::1]:8080/")
    assert (t.host, t.port) == ("::1", 8080)
