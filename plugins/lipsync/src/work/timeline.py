"""The frame timeline: how many frames the output has, and how they are cut into chunks for the server."""

from dataclasses import dataclass

from clients import wire

FPS = 25  # always: MuseTalk's audio features index by int(fps), so a 29.97 fps video would drift
MAX_CHUNK = 10 * FPS  # frames in one request: at most 10 s
RATE = 16000  # of the audio sent
FRAME_BYTES = 2 * RATE // FPS  # bytes of 16 kHz mono s16 audio in one frame
PAD_FRAMES = FPS // 5  # 0.2 s of real neighbouring audio on each side of a chunk, for Whisper's context
TAR_OVERHEAD = 1024  # bytes a tar member adds to its data: a header block and up to a block of padding


@dataclass(frozen=True)
class Chunk:
    start: int  # index of the chunk's first output frame
    count: int  # frames in the chunk
    real: int  # of those, how many come from the video; the rest repeat the last real frame


@dataclass(frozen=True)
class Plan:
    chunks: list[Chunk]
    frames: int  # frames of the output
    warning: str | None  # about a held last frame or a cut video


def plan(video_seconds, audio_seconds):
    """The output has the audio's length: a video that ends first holds its last frame, a longer one is cut."""
    total = max(1, round(audio_seconds * FPS))
    video = max(1, round(video_seconds * FPS))
    chunks = [
        Chunk(s, n := min(MAX_CHUNK, total - s), max(0, min(n, video - s)))
        for s in range(0, total, MAX_CHUNK)
    ]
    warning = None
    if total > video:
        warning = (
            f"the audio is {audio_seconds:.1f} s and the video {video_seconds:.1f} s: "
            f"the last frame is held for {(total - video) / FPS:.1f} s"
        )
    elif total < video:
        warning = f"the video is {video_seconds:.1f} s and the audio {audio_seconds:.1f} s: the video is cut to the audio"
    return Plan(chunks, total, warning)


def batches(frames, pixels):
    """(start, end) index pairs that cut JPEG `frames` of `pixels` px each into requests: frames are packed until the
    next one would pass the byte budget (CHUNK_BYTES, under the server's body limit) or the pixel budget (MAX_PIXELS,
    the server's memory bound), so a chunk of big frames is shorter than 10 s. A frame over a budget goes alone."""
    most = max(1, wire.MAX_PIXELS // max(1, pixels))
    out = []
    start = size = 0
    for i, f in enumerate(frames):
        cost = len(f) + TAR_OVERHEAD
        if i > start and (size + cost > wire.CHUNK_BYTES or i - start >= most):
            out.append((start, i))
            start = i
            size = 0
        size += cost
    if frames:
        out.append((start, len(frames)))
    return out


def audio_span(pcm, start, count, total):
    """(audio bytes, (samples before, samples after)) for the `count` frames from `start` of `total`: their own audio
    (zeros where `pcm` ends early) with up to PAD_FRAMES of the neighbouring audio on each side, none past the ends of
    the track."""
    before, after = min(PAD_FRAMES, start), min(PAD_FRAMES, total - start - count)
    lo, hi = (start - before) * FRAME_BYTES, (start + count + after) * FRAME_BYTES
    span = pcm[lo:hi]
    span += b"\0" * (hi - lo - len(span))
    return span, (before * FRAME_BYTES // 2, after * FRAME_BYTES // 2)
