"""The background music file: one safe read of a small PCM WAV with real audio in it.
Copied from plugins/video/src/media/music.py (behaviour identical)."""

import io
import os
import stat
import wave

from plugkit.cancel import Failure

MUSIC_MAX_BYTES = 64 * 1024 * 1024
CHANNELS = (1, 2)
RATES = (8000, 192000)
WIDTHS = (1, 4)  # bytes per sample


def load(path: str, name: str, limit: int) -> bytes:
    """The bytes of the file at `path`, read once: a regular file of at most `limit` bytes that is a PCM WAV with
    1-2 channels, 8000-192000 Hz, 1-4 bytes per sample and all the audio its header claims. Raises Failure naming
    `name`."""
    try:
        # O_NONBLOCK: opening a FIFO must not wait for a writer; O_NOFOLLOW: no symlink swapped in after the path check
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    except OSError:
        raise Failure(f"{name}: must be a regular file inside the in folder") from None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise Failure(f"{name}: must be a regular file inside the in folder")
        with os.fdopen(fd, "rb", closefd=False) as fh:
            raw = fh.read(limit + 1)
    except OSError:
        raise Failure(f"cannot read {name}") from None
    finally:
        os.close(fd)
    if len(raw) > limit:
        raise Failure(f"{name} is larger than {limit} bytes")
    try:
        with wave.open(io.BytesIO(raw), "rb") as w:
            channels, rate, width, frames = w.getnchannels(), w.getframerate(), w.getsampwidth(), w.getnframes()
            if frames == 0:
                raise Failure(f"{name} has no audio")
            if not CHANNELS[0] <= channels <= CHANNELS[1]:
                raise Failure(f"{name} has {channels} channels, only 1 or 2 are allowed")
            if not RATES[0] <= rate <= RATES[1]:
                raise Failure(f"{name} has sample rate {rate} Hz, only {RATES[0]}-{RATES[1]} are allowed")
            if not WIDTHS[0] <= width <= WIDTHS[1]:
                raise Failure(f"{name} has {width * 8}-bit samples, only 8 to 32 are allowed")
            if len(w.readframes(frames)) != frames * width * channels:
                raise Failure(f"{name} has less audio than its header claims")
    except (wave.Error, EOFError):
        raise Failure(f"{name} is not a PCM WAV file") from None
    return raw
