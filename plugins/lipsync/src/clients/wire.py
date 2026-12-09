"""The /sync wire format (a copy of server/src/wire.py: the plugin and the server are separate projects): a plain tar with a fixed set of member names, so no member name is ever a path.

Request: `meta.json` {"fps", "count", "pad": [before, after]}, `audio.wav` (16 kHz mono s16) and `f00000.jpg` ... one
JPEG per frame. `pad` is the number of samples at the start and at the end of the audio that are real neighbouring
audio, not part of the frames' own span: Whisper sees them, the features of the frames do not include them.
Response: `meta.json` {"found": [bool, ...]} and `f00000.jpg` ... in the same count and order.
"""

import io
import json
import math
import re
import tarfile
import wave
from dataclasses import dataclass

MAX_FRAMES = 300
MAX_SECONDS = 10  # of frames in one request
MAX_BODY = 200_000_000  # bytes, the sum of the members' sizes
CHUNK_BYTES = (
    150_000_000  # what the plugin packs into one request: MAX_BODY less room for the audio and tar blocks
)
MAX_REPLY = (
    400_000_000  # bytes of one answer; the server refuses to send more, the plugin refuses to read more
)
# NFR5, memory of one request (a 16 GB laptop with about 4 GB of models loaded must stay well clear of swapping):
#   body read into memory 200 MB, plus the unpacked frames 200 MB until the body is freed          = 0.4 GB peak
#   frames kept as JPEG bytes                                                                       = 0.2 GB
#   256x256 RGB face crops, 0.2 MB each, at most 300                                                = 0.06 GB
#   one decoded frame in detection and a few in the blend (3 B a pixel, 4096 x 4096 at most: 50 MB) = 0.2 GB
#   blended frames, already JPEG at q95 (about 1 B a pixel): MAX_PIXELS x 1 B                       = 0.3 GB
#   the answer tar, a copy of those                                                                 = 0.3 GB
# which is about 1.2 GB; MAX_PIXELS also keeps that answer under MAX_REPLY and the run time in line with the NFR1
# measure (10 s of 720p = 230 Mpx). 1080p fits 144 frames (5.8 s) and 4K 36 frames (1.4 s): the plugin splits a chunk.
MAX_PIXELS = 300_000_000  # width x height x frames of one request
MAX_PAD = 2 * 16000  # samples: at most 2 s of neighbouring audio each side
MAX_FPS = 120
RATE = 16000
FRAME = re.compile(r"f(\d{5})\.jpg")
NAMES = ("meta.json", "audio.wav")


class WireError(ValueError):
    """The body is not a valid /sync message; the text goes to the client."""


@dataclass(frozen=True)
class Request:
    fps: float
    pcm: bytes  # s16le mono 16 kHz, `pad[0]` samples before the frames' span and `pad[1]` after it
    frames: list[bytes]  # JPEG bytes, in order
    pad: tuple[int, int] = (0, 0)


def frame_name(i):
    return f"f{i:05d}.jpg"


def pack(members):
    """A tar of (name, bytes) pairs."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as t:
        for name, data in members:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            t.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def unpack(body):
    """{name: bytes} of a tar (bytes or a binary file object) whose members are only regular files named meta.json,
    audio.wav or fNNNNN.jpg, each once."""
    out = {}
    total = 0
    try:
        with tarfile.open(fileobj=body if isinstance(body, io.IOBase) else io.BytesIO(body), mode="r:") as t:
            for m in t:
                if not m.isreg() or not (m.name in NAMES or FRAME.fullmatch(m.name)):
                    raise WireError("unexpected member in the tar")
                if m.name in out:
                    raise WireError("repeated member in the tar")
                if len(out) >= MAX_FRAMES + len(NAMES):
                    raise WireError(f"too many members: at most {MAX_FRAMES} frames")
                total += m.size
                if total > MAX_BODY:
                    raise WireError(f"members are too large: at most {MAX_BODY} bytes")
                f = t.extractfile(m)
                if f is None:
                    raise WireError("unexpected member in the tar")
                out[m.name] = f.read()
    except tarfile.TarError, EOFError, OSError:
        raise WireError("body is not a tar archive") from None
    return out


def frames_of(members):
    """The frame members as a list, which must be numbered 0..n-1 without gaps."""
    names = sorted(n for n in members if FRAME.fullmatch(n))
    if names != [frame_name(i) for i in range(len(names))]:
        raise WireError("frames must be numbered f00000.jpg, f00001.jpg ... without gaps")
    return [members[n] for n in names]


def pack_request(fps, audio, frames, pad=(0, 0)):
    meta = json.dumps({"fps": fps, "count": len(frames), "pad": list(pad)}).encode()
    return pack(
        [("meta.json", meta), ("audio.wav", audio), *((frame_name(i), f) for i, f in enumerate(frames))]
    )


def pack_response(found, frames):
    return pack(
        [
            ("meta.json", json.dumps({"found": list(found)}).encode()),
            *((frame_name(i), f) for i, f in enumerate(frames)),
        ]
    )


def meta_of(members):
    try:
        meta = json.loads(members["meta.json"])
    except KeyError, ValueError:
        raise WireError("meta.json is missing or not JSON") from None
    if not isinstance(meta, dict):
        raise WireError("meta.json must be an object")
    return meta


def pad_of(meta):
    """(before, after) samples of neighbouring audio; (0, 0) when meta has no pad."""
    pad = meta.get("pad", [0, 0])
    if (
        not isinstance(pad, list)
        or len(pad) != 2
        or not all(isinstance(p, int) and not isinstance(p, bool) and 0 <= p <= MAX_PAD for p in pad)
    ):
        raise WireError(f"pad must be two sample counts of 0 to {MAX_PAD}")
    return pad[0], pad[1]


def pcm_of(audio, count, fps, pad=(0, 0)):
    """The s16 samples of a 16 kHz mono WAV that covers the `count` frames and the pad to within one frame."""
    try:
        with wave.open(io.BytesIO(audio), "rb") as w:
            if (w.getnchannels(), w.getsampwidth(), w.getframerate()) != (1, 2, RATE):
                raise WireError("audio.wav must be 16 kHz mono 16-bit")
            pcm = w.readframes(w.getnframes())
    except wave.Error, EOFError:
        raise WireError("audio.wav is not a WAV file") from None
    want = count * RATE / fps + sum(pad)
    if abs(len(pcm) // 2 - want) > RATE / fps:
        raise WireError("audio.wav must cover the frames: count / fps seconds, plus the pad")
    return pcm


def unpack_request(body):
    members = unpack(body)
    meta = meta_of(members)
    fps, count = meta.get("fps"), meta.get("count")
    if (
        isinstance(fps, bool)
        or not isinstance(fps, int | float)
        or not math.isfinite(fps)
        or not 0 < fps <= MAX_FPS
    ):
        raise WireError(f"fps must be a number above 0 and at most {MAX_FPS}")
    pad = pad_of(meta)
    frames = frames_of(members)
    if count != len(frames) or not frames:
        raise WireError("count must match the number of frames, and be at least 1")
    if len(frames) > MAX_FRAMES:
        raise WireError(f"at most {MAX_FRAMES} frames per request")
    if len(frames) > MAX_SECONDS * fps:
        raise WireError(f"at most {MAX_SECONDS} seconds of frames per request")
    if "audio.wav" not in members:
        raise WireError("audio.wav is missing")
    return Request(float(fps), pcm_of(members["audio.wav"], len(frames), fps, pad), frames, pad)


def unpack_response(body):
    """(found flags, JPEG frames)."""
    members = unpack(body)
    found = meta_of(members).get("found")
    frames = frames_of(members)
    if (
        not isinstance(found, list)
        or len(found) != len(frames)
        or not all(isinstance(b, bool) for b in found)
    ):
        raise WireError("found must be one true or false per frame")
    return found, frames
