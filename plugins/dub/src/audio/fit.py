"""How a spoken line fits its place in the video.

A segment's slot is the time from its start to its end (`end - start`). After it comes silence until the next
segment's start (`gap_after`; until the video's end for the last segment). A line is sped up to fit the slot, by at
most MAX_SPEED; what is still too long runs into that silence; what goes beyond it overlaps the next line.
No later line is moved: every clip starts at its segment's start."""

from dataclasses import dataclass

MAX_SPEED = 1.4
MIN_SLOT = 0.05  # seconds; a zero-length slot would divide by zero


@dataclass(frozen=True)
class Fit:
    speed: float  # atempo factor, 1.0 to MAX_SPEED
    overlap: float  # seconds of the sped-up line that run past the silence after it; 0 when it fits


def plan(slot, speech_len, gap_after):
    """The Fit of `speech_len` seconds of speech into `slot` seconds followed by `gap_after` seconds of silence."""
    speed = min(max(speech_len / max(slot, MIN_SLOT), 1.0), MAX_SPEED)
    over = speech_len / speed - slot
    return Fit(speed, max(over - gap_after, 0.0))
