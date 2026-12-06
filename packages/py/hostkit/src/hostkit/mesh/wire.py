"""The header frame of the mesh protocol: a 2-byte big-endian length, then that many bytes of a JSON object."""

from __future__ import annotations

import json
import struct

MESH_PROTO = 1
MAX_HEADER = 4096  # bytes of JSON; nothing larger is read or written
DEFAULT_PORT = 7900
MAX_NAME = 63  # characters of a machine name: it is the CN of the cert, which allows 64


class MeshError(Exception):
    """Anything that makes a mesh operation fail; the message is meant for the user."""


def _read_exact(sock, n: int) -> bytes:
    data = bytearray()
    while len(data) < n:
        chunk = sock.recv(n - len(data))
        if not chunk:
            raise MeshError("the connection ended early")
        data += chunk
    return bytes(data)


def write_header(sock, obj: dict) -> None:
    raw = json.dumps(obj, separators=(",", ":")).encode("utf-8")
    if len(raw) > MAX_HEADER:
        raise MeshError(f"header of {len(raw)} bytes is over the limit of {MAX_HEADER}")
    sock.sendall(struct.pack(">H", len(raw)) + raw)


def read_header(sock) -> dict:
    (size,) = struct.unpack(">H", _read_exact(sock, 2))
    if size == 0 or size > MAX_HEADER:
        raise MeshError(f"header length {size} is outside 1..{MAX_HEADER}")
    try:
        obj = json.loads(_read_exact(sock, size).decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as e:
        raise MeshError("header is not JSON") from e
    if not isinstance(obj, dict):
        raise MeshError("header is not a JSON object")
    return obj
