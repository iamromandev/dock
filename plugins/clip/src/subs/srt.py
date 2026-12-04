"""The SRT for one clip. `clean` and the SRT time and writer are copied from plugins/subtitle's subs/read.py (plugins
cannot import each other); `for_moment` is new."""

import re
from dataclasses import dataclass
from pathlib import Path

from text.segments import NON_SPEECH

TAGS = re.compile(r"</?[A-Za-z][^<>]*>")
OVERRIDES = re.compile(r"\{[^}]*\}")  # ASS override blocks: libass would obey {\fs200} or {\pos()} in SRT text


@dataclass(frozen=True)
class Cue:
    start_ms: int
    end_ms: int
    text: str


def stamp(ms, sep):
    s, ms = divmod(ms, 1000)
    m, s = divmod(s, 60)
    h, m = divmod(m, 60)
    return f"{h:02d}:{m:02d}:{s:02d}{sep}{ms:03d}"


def clean(text):
    """Text for burning: no {override} blocks, no HTML-like tags, no stray braces (they become parentheses)."""
    return OVERRIDES.sub("", TAGS.sub("", text)).replace("{", "(").replace("}", ")")


def for_moment(segs, first, last, offset, length=None):
    """Cues for segments first..last (inclusive), shifted so `offset` seconds (the clip start) is 0 and clamped to
    0..`length` (default: up to the last segment's end). A cue with no text or no time left is dropped."""
    top = (segs[last].end - offset) if length is None else length
    cues = []
    for seg in segs[first:last + 1]:
        start = max(0, round((seg.start - offset) * 1000))
        end = min(round(top * 1000), round((seg.end - offset) * 1000))
        text = " ".join(NON_SPEECH.sub("", clean(seg.text)).split())
        if text and end > start:
            cues.append(Cue(start, end, text))
    return cues


def write(cues, folder):
    """Writes clip.srt in `folder` as UTF-8 and returns its path."""
    out = [f"{n}\n{stamp(c.start_ms, ',')} --> {stamp(c.end_ms, ',')}\n{c.text}\n" for n, c in enumerate(cues, 1)]
    path = Path(folder) / "clip.srt"
    path.write_text("\n".join(out), encoding="utf-8")
    return path
