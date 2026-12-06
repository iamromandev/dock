"""App names and ports: what is safe in a container name and a label, and which port to publish."""

from __future__ import annotations

import re
import socket

from hostkit.host.errors import HostError

MAX_NAME = 40
MIN_PORT, MAX_PORT = 1024, 65535
_VALID = re.compile(r"[a-z0-9-]{1,40}")


def valid_name(name: str) -> str:
    """The name itself when it is 1 to 40 characters of [a-z0-9-]; else a HostError."""
    if not _VALID.fullmatch(name):
        raise HostError(f"invalid name '{name}': use 1 to {MAX_NAME} characters of a-z, 0-9 and '-'")
    return name


def clean_name(basename: str) -> str:
    """A valid name made from a folder's basename (lowercased, runs of other characters become one '-')."""
    cleaned = re.sub(r"[^a-z0-9]+", "-", basename.lower()).strip("-")[:MAX_NAME].strip("-")
    if not cleaned:
        raise HostError(f"cannot make a name from '{basename}': pass one with --name")
    return cleaned


def check_port(port: int) -> int:
    if not MIN_PORT <= port <= MAX_PORT:
        raise HostError(f"invalid port {port}: use {MIN_PORT} to {MAX_PORT}")
    return port


def port_busy(port: int) -> bool:
    """Can nothing bind 127.0.0.1:port right now?"""
    with socket.socket() as s:
        try:
            s.bind(("127.0.0.1", port))
        except OSError:
            return True
    return False


def free_port(start: int = 8000) -> int:
    """The first port from `start` up that can be bound on 127.0.0.1."""
    for port in range(start, MAX_PORT + 1):
        if not port_busy(port):
            return port
    raise HostError(f"no free port from {start} up")
