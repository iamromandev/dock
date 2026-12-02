"""One page over http(s): redirects followed by hand with every hop checked, the connection pinned to the address that
passed the check, and limits on the size (compressed and decompressed) and the total time."""

import http.client
import os
import re
import socket
import ssl
import threading
import time
import urllib.parse
import zlib
from typing import NamedTuple

from net.address import Target, check_url, resolve_public
from plugkit import env
from plugkit.cancel import Call, Cancelled, Failure

USER_AGENT = "dock-web/0.1"
MAX_REDIRECTS = 5
REDIRECTS = (301, 302, 303, 307, 308)
HTML_TYPES = ("text/html", "application/xhtml+xml")
DEFAULT_MAX_BYTES = 10485760
DEFAULT_TIMEOUT = 20
CHUNK = 65536
ALLOW_VAR, MAX_VAR, TIMEOUT_VAR = "DOCK_WEB_ALLOW_PRIVATE", "DOCK_WEB_MAX_BYTES", "DOCK_WEB_TIMEOUT"


class Page(NamedTuple):
    final_url: str
    content_type: str
    charset: str | None  # from the Content-Type header, if it named one
    body: bytes  # decompressed


def settings():
    """(allow_private, max_bytes, timeout) from the environment. Raises Failure naming a bad variable."""
    raw = os.environ.get(ALLOW_VAR, "").strip().lower()
    if raw not in ("", "0", "false", "1", "true"):
        raise Failure(f"{ALLOW_VAR} must be 1, true, 0 or false, not {raw[:30]!r}")
    return (raw in ("1", "true"), env.positive_int(MAX_VAR, DEFAULT_MAX_BYTES),
            env.positive_int(TIMEOUT_VAR, DEFAULT_TIMEOUT))


class Limits:
    def __init__(self, max_bytes, timeout):
        self.max_bytes, self.timeout = max_bytes, timeout
        self.deadline = time.monotonic() + timeout
        self.expired = threading.Event()  # set by the deadline timer just before it hangs up on the socket

    def remaining(self):
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise self.timed_out()
        return left

    def timed_out(self):
        return Failure(f"web: timed out after {self.timeout} s ({TIMEOUT_VAR}={self.timeout})")

    def too_big(self):
        return Failure(f"web: the page is larger than {self.max_bytes} bytes ({MAX_VAR}={self.max_bytes})")


def handshake(sock: ssl.SSLSocket, call: Call, limits: Limits):
    """The TLS handshake in short steps, so a cancel is noticed even if hanging up on the socket does not wake the
    read (it does not always)."""
    while True:
        sock.settimeout(min(limits.remaining(), 0.25))
        try:
            sock.do_handshake()
            return
        except TimeoutError:
            if call.cancelled():
                raise Cancelled() from None


def connect(target: Target, ips, call: Call, limits: Limits):
    """A socket to the first of `ips` that answers; for https, with TLS on top (certificate checked for the host name).
    The host name is never resolved again."""
    last: OSError | None = None
    for ip in ips:
        try:
            sock = socket.create_connection((ip, target.port), timeout=limits.remaining())
        except OSError as e:
            last = e
            continue
        try:
            call.register(sock)
            if target.scheme == "https":
                sock.settimeout(limits.remaining())
                # the handshake runs after the SSLSocket is registered, so a cancel can hang up on it
                sock = ssl.create_default_context().wrap_socket(sock, server_hostname=target.host,
                                                                do_handshake_on_connect=False)
                call.register(sock)
                handshake(sock, call, limits)
        except BaseException:
            sock.close()
            raise
        return sock
    if isinstance(last, TimeoutError):
        raise limits.timed_out()
    raise Failure(f"web: cannot connect to {target.host}: {(last.strerror if last else None) or last or 'no address'}")


class Inflater:
    """gzip or deflate decoding that never produces more than `limit` bytes."""

    def __init__(self, encoding, limit, too_big):
        self.encoding, self.limit, self.too_big = encoding, limit, too_big
        self.obj = None
        self.total = 0

    def make(self, first):
        if self.encoding == "gzip":
            return zlib.decompressobj(16 + zlib.MAX_WBITS)
        zlib_header = len(first) > 1 and first[0] & 0x0F == 8 and (first[0] * 256 + first[1]) % 31 == 0
        return zlib.decompressobj(zlib.MAX_WBITS if zlib_header else -zlib.MAX_WBITS)

    def feed(self, data):
        if self.obj is not None and self.obj.eof:  # a new chunk after the end of a member
            data = self.next_member(data)
            if not data:
                return b""
        if self.obj is None:
            self.obj = self.make(data)
        out = []
        buf = data
        try:
            while buf:
                piece = self.obj.decompress(buf, self.limit - self.total + 1)
                self.total += len(piece)
                if self.total > self.limit:
                    raise self.too_big()
                out.append(piece)
                buf = self.obj.unconsumed_tail
                if self.obj.eof:
                    buf = self.next_member(self.obj.unused_data)
        except zlib.error:
            raise Failure(f"web: the {self.encoding} data from the server is broken") from None
        return b"".join(out)

    def next_member(self, rest):
        """Starts a new decoder for another gzip member in `rest` and returns `rest`; b"" if there is none (anything
        else after the end of the data is ignored)."""
        if self.encoding != "gzip" or not rest.startswith(b"\x1f\x8b"):
            return b""
        self.obj = self.make(rest)
        return rest


def read_body(resp, sock, limits: Limits, call: Call):
    encoding = (resp.getheader("Content-Encoding") or "identity").strip().lower()
    if encoding not in ("identity", "gzip", "deflate"):
        raise Failure(f"web: unsupported Content-Encoding {encoding[:30]!r}")
    declared = (resp.getheader("Content-Length") or "").strip()
    length = int(declared) if re.fullmatch(r"[0-9]+", declared) else None  # anything else counts as missing
    if length is not None and length > limits.max_bytes:
        raise limits.too_big()
    inflater = Inflater(encoding, limits.max_bytes, limits.too_big) if encoding != "identity" else None
    parts, raw = [], 0
    while not resp.isclosed():  # the response closes itself after its last byte
        if call.cancelled():
            raise Cancelled()
        sock.settimeout(limits.remaining())
        chunk = resp.read1(CHUNK)  # whatever has arrived, so the deadline is checked between chunks
        if not chunk:
            break
        raw += len(chunk)
        if raw > limits.max_bytes:
            raise limits.too_big()
        parts.append(inflater.feed(chunk) if inflater else chunk)
        limits.remaining()
    if limits.expired.is_set():
        raise limits.timed_out()
    if length is not None and raw < length:
        raise Failure("web: the page was cut off (the server sent fewer bytes than it announced)")
    return b"".join(parts)


def one_hop(target: Target, ips, call: Call, limits: Limits):
    """GET one URL; returns (response, connection, socket). The caller closes the connection."""
    sock = connect(target, ips, call, limits)
    conn = http.client.HTTPConnection(target.host, target.port)
    conn.sock = sock  # already connected (and wrapped for https): http.client never connects by itself
    try:
        sock.settimeout(limits.remaining())
        conn.request("GET", target.path, headers={
            "Host": target.netloc, "User-Agent": USER_AGENT, "Accept-Encoding": "gzip, deflate",
            "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.1", "Connection": "close"})
        return conn.getresponse(), conn, sock
    except BaseException:
        conn.close()
        raise


def fetch(url, call: Call, *, allow_private, max_bytes, timeout):
    """The page at `url` after at most five redirects. Raises Failure (a message to show) or Cancelled."""
    limits = Limits(max_bytes, timeout)
    # Every read restarts a socket timeout, so a server that drips bytes could hold a read for ever: at the deadline
    # this timer hangs up on whichever socket is current, which ends the read with an error.
    timer = threading.Timer(timeout, hang_up, (call, limits))
    timer.daemon = True
    timer.start()
    try:
        return follow(url, call, limits, allow_private)
    finally:
        timer.cancel()


def hang_up(call: Call, limits: Limits):
    limits.expired.set()
    sock = call.sock
    if sock is not None:
        call.hang_up(sock)


def follow(url, call: Call, limits: Limits, allow_private):
    redirects = 0
    while True:
        if call.cancelled():
            raise Cancelled()
        target = check_url(url)
        ips = resolve_public(target.host, target.port, allow_private)
        conn = None
        try:
            resp, conn, sock = one_hop(target, ips, call, limits)
            if limits.expired.is_set():  # the headers ended because the timer hung up, not because the server was done
                raise limits.timed_out()
            if resp.status in REDIRECTS and resp.getheader("Location"):
                redirects += 1
                if redirects > MAX_REDIRECTS:
                    raise Failure("web: too many redirects")
                url = urllib.parse.urljoin(target.url, resp.getheader("Location").strip())
                continue
            if resp.status != 200:
                raise Failure(f"web: the server answered {resp.status} {resp.reason}".rstrip())
            kind = (resp.headers.get_content_type() if resp.getheader("Content-Type") else "").lower()
            if kind not in HTML_TYPES:
                hint = "; use dm to download it" if kind else ""
                raise Failure(f"web: {target.url} is {kind or 'of an unknown type'}, not an HTML page{hint}")
            charset = resp.headers.get_content_charset()
            return Page(target.url, kind, charset, read_body(resp, sock, limits, call))
        except TimeoutError:
            raise limits.timed_out() from None
        except (OSError, http.client.HTTPException) as e:
            if call.cancelled():
                raise Cancelled() from None
            if limits.expired.is_set():
                raise limits.timed_out() from None
            raise Failure(f"web: the connection to {target.host} failed: {type(e).__name__}") from None
        finally:
            if conn is not None:
                conn.close()
