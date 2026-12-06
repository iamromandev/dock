"""The header frame: a 2-byte length, then JSON, at most 4096 bytes."""

import socket
import struct

import pytest
from hostkit.mesh import wire


@pytest.fixture
def pair():
    a, b = socket.socketpair()
    yield a, b
    a.close()
    b.close()


def test_a_header_round_trips(pair):
    # bug: an off-by-one in the length prefix corrupts every message
    wire.write_header(pair[0], {"t": "hello", "n": "é"})
    assert wire.read_header(pair[1]) == {"t": "hello", "n": "é"}


def test_a_header_over_the_limit_is_refused_on_write(pair):
    # bug: an unbounded write lets a peer be sent more than it will accept
    with pytest.raises(wire.MeshError):
        wire.write_header(pair[0], {"x": "a" * wire.MAX_HEADER})


@pytest.mark.parametrize("raw", [
    struct.pack(">H", 5000) + b"x" * 10,   # announces more than the limit
    struct.pack(">H", 0),                  # empty
    struct.pack(">H", 3) + b"abc",         # not JSON
    struct.pack(">H", 2) + b"[]",          # JSON but not an object
    struct.pack(">H", 10) + b"{}",         # connection ends before the announced length
])
def test_a_bad_frame_is_refused_on_read(pair, raw):
    # bug: trusting the length or the JSON type lets a stranger crash or stall the reader
    pair[0].sendall(raw)
    pair[0].shutdown(socket.SHUT_WR)
    with pytest.raises(wire.MeshError):
        wire.read_header(pair[1])
