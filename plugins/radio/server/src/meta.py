"""Now-playing title of an Icecast/Shoutcast stream, read from its in-band ICY metadata."""

import re
import time

import text
import urls

MAX_READ = 65536  # bytes read from the stream, headers excluded
_TITLE = re.compile(rb"StreamTitle='(.*?)';", re.DOTALL)


class _Reader:
    """Exact-length reads from a socket after the response head, all before one deadline."""

    def __init__(self, sock, buf, deadline):
        self.sock, self.buf, self.deadline = sock, bytearray(buf), deadline

    def read(self, n):
        """Exactly n bytes; None if the stream ends or time runs out."""
        while len(self.buf) < n:
            left = self.deadline - time.monotonic()
            if left <= 0:
                return None
            self.sock.settimeout(left)
            chunk = self.sock.recv(4096)
            if not chunk:
                return None
            self.buf += chunk
        out = bytes(self.buf[:n])
        del self.buf[:n]
        return out


def title(url, timeout=5):
    """The current StreamTitle of the stream at `url`, or None on any problem.

    The URL is vetted first and the connection goes to a vetted address; redirects are not followed. `timeout`
    covers the lookup, the connection, the headers and the reads together.
    """
    deadline = time.monotonic() + timeout
    sock = None
    try:
        canonical, addrs = urls.vet(url, deadline=deadline)
        sock, status, headers, rest = urls.open_request(canonical, addrs, "GET", ["Icy-MetaData: 1"], deadline)
        if status != 200:
            return None
        metaint = int(headers.get("icy-metaint", ""))
        if not 0 < metaint <= MAX_READ - 1 - 255 * 16:
            return None
        reader = _Reader(sock, rest, deadline)
        if reader.read(metaint) is None:
            return None
        length = reader.read(1)
        if length is None or length[0] == 0:
            return None
        block = reader.read(length[0] * 16)
        if block is None:
            return None
        found = _TITLE.search(block)
        if found is None:
            return None
        return text.clean(found.group(1).decode("utf-8", "replace")) or None
    except (OSError, ValueError):
        return None
    finally:
        if sock is not None:
            sock.close()
