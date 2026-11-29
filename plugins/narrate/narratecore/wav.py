"""The WAV file: 16-bit mono PCM chunks joined under one header."""

import io
import wave

SAMPLE_RATE = 24000


def encode(pieces):
    """The bytes of a WAV file holding the PCM `pieces` (16-bit little-endian mono) one after another."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        for pcm in pieces:
            w.writeframes(pcm)
    return buf.getvalue()
