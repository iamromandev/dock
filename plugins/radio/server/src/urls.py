"""Validation of station URLs: http(s) only, public hosts only, redirects followed and vetted hop by hop.

Every URL is rebuilt from its vetted parts, so the string that reaches ffplay is the one that was checked (no
`#@` or `\\@` tricks that two URL parsers read differently). Requests go to the vetted addresses, not to a second
lookup. The player still resolves and follows redirects by itself; see the README for the gaps that leaves.
"""

import concurrent.futures
import ipaddress
import re
import socket
import ssl
import time
import urllib.parse

MAX_URL = 2000  # characters
MAX_HOPS = 5
TOTAL = 15  # seconds for a whole check, all hops together
MAX_HEAD = 16384  # bytes of response head
REDIRECTS = (301, 302, 303, 307, 308)
_UNSAFE = re.compile(r"[#\\\x00-\x20\x7f]")  # characters that different URL parsers read differently
_HOST = re.compile(r"[a-z0-9._-]+")
_NON_ASCII = re.compile(r"[^\x00-\x7f]+")
_pool = concurrent.futures.ThreadPoolExecutor(max_workers=4, thread_name_prefix="radio-dns")
UNSAFE_MESSAGE = "url must not contain '#', '\\', spaces or control characters"


def _public(addr):
    ip = ipaddress.ip_address(addr.split("%", 1)[0])
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    bad = ip.is_loopback or ip.is_private or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified
    return not bad and ip.is_global


def _left(deadline):
    left = deadline - time.monotonic()
    if left <= 0:
        raise TimeoutError("deadline passed")
    return left


def _canonical_host(host):
    if ":" in host:  # IPv6 literal
        if "%" in host:
            raise ValueError("url has an invalid host")
        try:
            return str(ipaddress.IPv6Address(host))
        except ValueError:
            raise ValueError("url has an invalid host") from None
    try:
        host = host.encode("idna").decode("ascii").lower()
    except UnicodeError:
        raise ValueError("url has an invalid host") from None
    if not _HOST.fullmatch(host):
        raise ValueError("url has an invalid host")
    return host


def vet(url, resolve=None, deadline=None):
    """Check the shape and the addresses of one URL. Returns (canonical url, addresses); raises ValueError."""
    if len(url) > MAX_URL:
        raise ValueError(f"url is too long (over {MAX_URL} characters)")
    if _UNSAFE.search(url):
        raise ValueError(UNSAFE_MESSAGE)
    try:
        parts = urllib.parse.urlsplit(url)
        host, port = parts.hostname, parts.port
    except ValueError:
        raise ValueError("url is not valid") from None
    if parts.scheme not in ("http", "https"):
        raise ValueError("url must start with http:// or https://")
    if "@" in parts.netloc:
        raise ValueError("url must not contain user information")
    if not host:
        raise ValueError("url has no host")
    if port == 0:
        raise ValueError("url has an invalid port")
    host = _canonical_host(host)
    netloc = (f"[{host}]" if ":" in host else host) + (f":{port}" if port is not None else "")
    path, query = (_NON_ASCII.sub(lambda m: urllib.parse.quote(m.group()), s) for s in (parts.path or "/", parts.query))
    canonical = urllib.parse.urlunsplit((parts.scheme, netloc, path, query, ""))
    resolve = resolve or socket.getaddrinfo
    if deadline is None:
        deadline = time.monotonic() + TOTAL
    try:
        future = _pool.submit(resolve, host, port or (443 if parts.scheme == "https" else 80), type=socket.SOCK_STREAM)
        try:
            infos = future.result(_left(deadline))
        except BaseException:
            future.cancel()
            raise
    except (OSError, UnicodeError):  # includes the timeout
        raise ValueError("host could not be resolved") from None
    addrs = list(dict.fromkeys(info[4][0] for info in infos))
    if not addrs or not all(_public(a) for a in addrs):
        raise ValueError("host is not a public address")
    return canonical, addrs


def open_socket(scheme, host, port, addrs, deadline):
    """Connect (and for https, handshake) to the first reachable vetted address. Raises OSError."""
    port = port or (443 if scheme == "https" else 80)
    error = OSError("no address to connect to")
    for addr in addrs:
        try:
            sock = socket.create_connection((addr, port), timeout=_left(deadline))
        except OSError as e:
            error = e
            continue
        if scheme == "https":
            try:
                sock = ssl.create_default_context().wrap_socket(sock, server_hostname=host)
            except BaseException:
                sock.close()
                raise
        return sock
    raise error


def _read_head(sock, deadline):
    """Read a response head (HTTP or a Shoutcast v1 `ICY` status line). Returns (status, headers, rest of bytes)."""
    buf = b""
    while b"\r\n\r\n" not in buf:
        if len(buf) > MAX_HEAD:
            raise OSError("response head too long")
        sock.settimeout(_left(deadline))
        chunk = sock.recv(4096)
        if not chunk:
            raise OSError("connection closed before the response head ended")
        buf += chunk
    head, _, rest = buf.partition(b"\r\n\r\n")
    first, *lines = head.decode("latin-1").split("\r\n")
    fields = first.split(" ", 2)
    if len(fields) < 2 or not (fields[0].startswith("HTTP/") or fields[0] == "ICY") or not fields[1].isdecimal():
        raise OSError("not an HTTP response")
    headers = {}
    for line in lines:
        name, sep, value = line.partition(":")
        if sep:
            headers.setdefault(name.strip().lower(), value.strip())
    return int(fields[1]), headers, rest


def open_request(canonical, addrs, method, extra, deadline):
    """Send one request for a vetted URL to a vetted address and read the response head.

    Returns (socket, status, headers, bytes read past the head); the caller closes the socket. Raises OSError.
    """
    parts = urllib.parse.urlsplit(canonical)
    host, port = parts.hostname, parts.port
    sock = open_socket(parts.scheme, host, port, addrs, deadline)
    try:
        hostport = (f"[{host}]" if ":" in host else host) + (f":{port}" if port is not None else "")
        target = urllib.parse.urlunsplit(("", "", parts.path, parts.query, ""))
        lines = [f"{method} {target} HTTP/1.1", f"Host: {hostport}", "User-Agent: dock-radio", "Accept: */*",
                 "Connection: close", *extra, "", ""]
        sock.settimeout(_left(deadline))
        sock.sendall("\r\n".join(lines).encode("ascii"))
        return (sock, *_read_head(sock, deadline))
    except BaseException:
        sock.close()
        raise


def _probe(canonical, addrs, method, deadline):
    """One request without reading the body. Returns (status, location)."""
    extra = ["Range: bytes=0-0"] if method == "GET" else []
    sock, status, headers, _ = open_request(canonical, addrs, method, extra, deadline)
    sock.close()
    return status, headers.get("location")


def check(url, resolve=None):
    """Return the final (canonical) URL after following redirects, or raise ValueError(reason)."""
    deadline = time.monotonic() + TOTAL
    for _ in range(MAX_HOPS + 1):
        url, addrs = vet(url, resolve, deadline)
        try:
            status, location = _probe(url, addrs, "HEAD", deadline)
            if status in (405, 501):
                status, location = _probe(url, addrs, "GET", deadline)
        except OSError:
            raise ValueError("url could not be reached") from None
        if status not in REDIRECTS or not location:
            return url
        if len(location) > MAX_URL or _UNSAFE.search(location):
            raise ValueError(f"redirect location: {UNSAFE_MESSAGE}")
        url = urllib.parse.urljoin(url, location)
    raise ValueError(f"too many redirects (over {MAX_HOPS})")
