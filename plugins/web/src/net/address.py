"""Which URLs and addresses the plugin may connect to: http(s) only, and nothing on a private network."""

import ipaddress
import re
import socket
import urllib.parse
from typing import NamedTuple

from plugkit.cancel import Failure

DEFAULT_PORTS = {"http": 80, "https": 443}
SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*:(//|(?!\d+(?:[/?#]|$)))")  # "host:8080/x" is not a scheme
QUOTE_SAFE = "/%:@!$&'()*+,;=-._~"


class Target(NamedTuple):
    scheme: str
    host: str
    port: int
    path: str  # with the query

    @property
    def netloc(self):
        host = f"[{self.host}]" if ":" in self.host else self.host
        return host if self.port == DEFAULT_PORTS[self.scheme] else f"{host}:{self.port}"

    @property
    def url(self):
        return f"{self.scheme}://{self.netloc}{self.path}"


def check_url(url):
    """The Target for `url`, normalised: https:// added when there is no scheme, the fragment dropped, the domain in
    punycode, spaces and other unsafe characters percent-encoded. Raises Failure for any other scheme, user:password,
    a missing host or a bad port."""
    url = url.strip()
    if any(ord(c) < 32 or ord(c) == 127 for c in url):
        raise Failure("web: the URL contains control characters")
    if not SCHEME.match(url):
        url = "https://" + url
    try:
        parts = urllib.parse.urlsplit(url)
        port = parts.port
        host = parts.hostname
    except ValueError:
        raise Failure("web: not a valid URL") from None
    if parts.scheme.lower() not in DEFAULT_PORTS:
        raise Failure("web: only http(s) URLs are supported")
    if "@" in parts.netloc:
        raise Failure("web: URLs with user:password are not supported")
    if not host:
        raise Failure("web: the URL has no host")
    if port is not None and not 1 <= port <= 65535:
        raise Failure("web: not a valid URL (bad port)")
    try:
        host = host.encode("idna").decode("ascii")
    except UnicodeError:
        raise Failure("web: not a valid host name") from None
    scheme = parts.scheme.lower()
    path = urllib.parse.quote(parts.path or "/", safe=QUOTE_SAFE)
    if parts.query:
        path += "?" + urllib.parse.quote(parts.query, safe=QUOTE_SAFE + "?")
    return Target(scheme, host.lower(), port or DEFAULT_PORTS[scheme], path)


def is_private(ip):
    """True for loopback, private, link-local, multicast, reserved and unspecified addresses (and any other address
    that is not globally routable), also in their IPv4-mapped form."""
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return (ip.is_loopback or ip.is_private or ip.is_link_local or ip.is_multicast or ip.is_reserved
            or ip.is_unspecified or not ip.is_global)


def resolve_public(host, port, allow_private):
    """The addresses of `host`, each one checked; raises Failure if any is private (unless allow_private)."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError):
        raise Failure(f"web: cannot resolve {host}") from None
    found: list[str] = []
    for *_, sockaddr in infos:
        text = str(sockaddr[0]).partition("%")[0]
        try:
            ip = ipaddress.ip_address(text)
        except ValueError:
            continue
        if not allow_private and is_private(ip):
            raise Failure(f"web: {host} is a private address")
        if text not in found:
            found.append(text)
    if not found:
        raise Failure(f"web: cannot resolve {host}")
    return found
