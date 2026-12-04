"""A Whisper transcript made into numbered segments: ordered, without overlaps or non-speech. Copied from plugins/dub
(plugins cannot import each other)."""

import re
from dataclasses import dataclass

MIN_SLOT = 0.3  # seconds; a segment with a shorter slot is merged into the next (the last, into the previous)
MAX_CHARS = 1000  # characters of one segment's text
# [Music], (applause), ♪ sung words ♪ and stray ♪: removed in one pass, each character matched one way, so no backtracking
NON_SPEECH = re.compile(r"\[[^\]]*\]|\([^)]*\)|♪[^♪]*♪|♪")


@dataclass(frozen=True)
class Seg:
    i: int  # 1-based
    start: float  # seconds
    end: float
    text: str


def clean(raw, duration):
    """The segments of `raw` [(start, end, text)] as Seg numbered from 1: sorted by start, each end at most the next
    start, non-speech dropped, short slots merged into the next one, text capped at MAX_CHARS (at a space). `duration` is the
    video's length in seconds."""
    kept = [(s, e, t.strip()) for s, e, t in sorted(raw, key=lambda r: r[0]) if NON_SPEECH.sub('', t).strip()]
    kept = [(s, min(e, kept[n + 1][0]) if n + 1 < len(kept) else e, t) for n, (s, e, t) in enumerate(kept)]
    merged: list[list] = []
    carry = None  # a short segment waiting to join the next
    for n, (start, end, text) in enumerate(kept):
        if carry:
            start, text = carry[0], f"{carry[1]} {text}"
            carry = None
        following = kept[n + 1][0] if n + 1 < len(kept) else duration
        if following - start < MIN_SLOT and n + 1 < len(kept):
            carry = (start, text)
            continue
        merged.append([start, end, text])
    while len(merged) > 1 and duration - merged[-1][0] < MIN_SLOT:  # a last slot too short to voice
        _, end, text = merged.pop()
        merged[-1][1:] = [end, f"{merged[-1][2]} {text}"]
    return [Seg(i, s, e, cap(t)) for i, (s, e, t) in enumerate(merged, 1)]


def cap(text):
    """`text` of at most MAX_CHARS characters, cut at the last whitespace before the limit if there is one."""
    if len(text) <= MAX_CHARS:
        return text
    head = text[:MAX_CHARS]
    cut = max((i for i, c in enumerate(head) if c.isspace()), default=0)
    return head[:cut].rstrip() if cut else head


def slot(segs, i, duration):
    """The seconds available to segment `i` (0-based): up to the next start, or the video's end for the last."""
    return (segs[i + 1].start if i + 1 < len(segs) else duration) - segs[i].start
