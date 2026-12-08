"""32-bit float WAV bytes of interleaved array('f') samples, for the server and for ffmpeg."""

import struct
from array import array
from sys import byteorder

RATE = 48000
SLICE = 1 << 20  # samples written at a time


def header(size, channels, rate=RATE):
    """The WAV header of `size` bytes of 32-bit float samples."""
    fmt = struct.pack("<HHIIHH", 3, channels, rate, rate * channels * 4, channels * 4, 32)
    head = b"fmt " + struct.pack("<I", len(fmt)) + fmt + b"data" + struct.pack("<I", size)
    return b"RIFF" + struct.pack("<I", 4 + len(head) + size) + b"WAVE" + head


def pack(samples, channels, rate=RATE):
    data = array("f", samples)
    if byteorder == "big":
        data.byteswap()
    raw = data.tobytes()
    return header(len(raw), channels, rate) + raw


def unpack(body, channels, rate=RATE):
    """The samples of a 32-bit float WAV with `channels` channels at `rate`; None when it is anything else."""
    if len(body) < 44 or body[:4] != b"RIFF" or body[8:12] != b"WAVE":
        return None
    fmt = data = None
    pos = 12
    while pos + 8 <= len(body):
        tag, size = struct.unpack_from("<4sI", body, pos)
        chunk = body[pos + 8 : pos + 8 + size]
        if tag == b"fmt ":
            fmt = chunk
        elif tag == b"data":
            data = chunk
            break
        pos += 8 + size + (size & 1)
    if fmt is None or data is None or len(fmt) < 16:
        return None
    if struct.unpack_from("<HHIIHH", fmt) != (3, channels, rate, rate * channels * 4, channels * 4, 32):
        return None
    samples = array("f")
    samples.frombytes(data[: len(data) // (4 * channels) * 4 * channels])
    if byteorder == "big":
        samples.byteswap()
    return samples


def write(path, samples, channels, stop=None):
    """Streams the WAV to `path` in slices, so the whole file is never built in memory. `stop()` is called between slices
    and may raise to end the write."""
    with open(path, "wb") as fh:
        fh.write(header(len(samples) * 4, channels))
        for start in range(0, len(samples), SLICE):
            if stop:
                stop()
            piece = array("f", samples[start : start + SLICE])
            if byteorder == "big":
                piece.byteswap()
            piece.tofile(fh)

