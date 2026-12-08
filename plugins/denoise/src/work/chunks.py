"""Long audio in chunks of at most 60 s that overlap by 1 s, and the chunks joined back with an equal-power crossfade.
Samples are interleaved float arrays (array('f')); `channels` says how many are interleaved."""

import math
from array import array

RATE = 48000
SIZE = 60  # seconds in a chunk
OVERLAP = 1  # seconds two neighbouring chunks share


def split(samples, channels, rate=RATE, size=SIZE, overlap=OVERLAP):
    """Chunks of `size` s whose starts are `size - overlap` s apart; the last one ends with the audio."""
    frames = len(samples) // channels
    span, ov = size * rate, overlap * rate
    out = []
    start = 0
    while True:
        end = min(start + span, frames)
        out.append(samples[start * channels : end * channels])
        if end == frames:
            return out
        start = end - ov


def join(parts, channels, rate=RATE, overlap=OVERLAP, consume=False, stop=None):
    """The chunks as one array: neighbours share `overlap` s, which is crossfaded so that the power stays equal.
    Inverse of split: the length is the sum of the chunks minus one overlap per seam. With `consume` each chunk in
    `parts` is replaced by None once it is used, so memory is freed as the result grows. `stop()` is called per chunk
    and may raise to end the join."""
    ov = min(overlap * rate, *(len(p) // channels for p in parts)) if len(parts) > 1 else 0
    out = parts[0] if consume else array("f", parts[0])
    if consume:
        parts[0] = None
    for k in range(1, len(parts)):
        if stop:
            stop()
        part = parts[k]
        if consume:
            parts[k] = None
        head = len(out) - ov * channels
        for i in range(ov):
            angle = (i + 0.5) / ov * math.pi / 2
            fade_out, fade_in = math.cos(angle), math.sin(angle)
            for c in range(channels):
                k = i * channels + c
                out[head + k] = out[head + k] * fade_out + part[k] * fade_in
        out.extend(memoryview(part)[ov * channels :])
    return out
