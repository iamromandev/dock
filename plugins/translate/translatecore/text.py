"""The text to translate: decoding and cutting a plain text into chunks that fit one call."""

import re

from dock_plugin.cancel import Failure

LIMIT = 12_000  # characters of text sent in one call
BUDGET = 3_000  # estimated tokens of text sent in one call (the model's context is client.NUM_CTX)


def decode(raw):
    """The text of a file's bytes as UTF-8, a leading BOM kept (subtitles keep it). Raises Failure."""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        raise Failure("file is not UTF-8 text") from None


def estimate(text):
    """A cautious count of the tokens in `text`: 1 per 4 ASCII characters, 1 per other character."""
    ascii_chars = sum(c < "\x80" for c in text)
    return ascii_chars / 4 + (len(text) - ascii_chars)


def reach(text, limit, budget):
    """How many leading characters of `text` fit in `limit` characters and `budget` estimated tokens."""
    cost = 0.0
    for i, c in enumerate(text[:limit]):
        cost += 0.25 if c < "\x80" else 1.0
        if cost > budget:
            return max(i, 1)
    return min(len(text), limit)


def fits(text, limit=LIMIT, budget=BUDGET):
    return len(text) <= limit and estimate(text) <= budget


def chunk(text, limit=LIMIT, budget=BUDGET):
    """Cuts `text` into parts of at most `limit` characters and `budget` estimated tokens, each cut at the last
    paragraph break in the window, else the last sentence end, else the last space (each only past half the window,
    so no part is tiny), else hard at the end of the window."""
    parts = []
    rest = text.strip()
    while not fits(rest, limit, budget):
        size = reach(rest, limit, budget)
        window = rest[:size]
        half = size / 2
        cut = window.rfind("\n\n")
        if cut <= half:
            cut = max((m.start() + 1 for m in re.finditer(r"[.!?]\s", window)), default=0)
        if cut <= half:
            cut = max((m.start() for m in re.finditer(r"\s", window)), default=0)
        cut = cut if cut > half else size
        parts.append(rest[:cut].strip())
        rest = rest[cut:].strip()
    if rest:
        parts.append(rest)
    return parts
