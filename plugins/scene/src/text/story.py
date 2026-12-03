"""A story as plain text and as numbered sentences. The sentences joined together equal the plain text."""

import re

MAX_CHARS = 30_000

ABBREVIATIONS = frozenset({"mr", "mrs", "ms", "dr", "st", "jr", "sr", "vs", "etc", "e.g", "i.e"})

FRONT_MATTER = re.compile(r"\A---[ \t]*\n(?=[A-Za-z_][\w-]*[ \t]*:).*?\n---[ \t]*(?:\n|\Z)", re.S)  # YAML-like only
HTML_TAG = re.compile(r"</?[A-Za-z][A-Za-z0-9-]*(?:\s[^<>]{0,300})?/?>|<![^<>\n]{0,300}>")  # bounded: no quadratic scan
IMAGE = re.compile(r"!\[([^\]\n]{0,300})\]\([^)\n]{0,2000}\)")
LINK = re.compile(r"\[([^\]\n]{0,300})\]\([^)\n]{0,2000}\)")
HEADING = re.compile(r"^[ \t]{0,3}#{1,6}(?:[ \t]+|$)")
QUOTE = re.compile(r"^[ \t]*(?:>[ \t]?)+")
BULLET = re.compile(r"^[ \t]*(?:[-*+]|\d+[.)])[ \t]+")
LOOSE_UNDERSCORE = re.compile(r"(?<!\w)_+|_+(?!\w)")  # emphasis, not the underscore inside snake_case

END = re.compile(r"([.!?…])[\"')\]\u201d\u2019]*\s+")
SINGLE_LETTERS = re.compile(r"(?:[^\W\d_]\.)*[^\W\d_]")  # "A", "A.B", "e.g"


def plain(md: str) -> str:
    """The Markdown text without its markup: front matter, HTML tags, heading, quote and list markers,
    emphasis, code ticks and link targets (the link text stays)."""
    text = HTML_TAG.sub("", FRONT_MATTER.sub("", md))
    lines = []
    for line in text.split("\n"):
        line = BULLET.sub("", QUOTE.sub("", HEADING.sub("", line)))
        line = LINK.sub(r"\1", IMAGE.sub(r"\1", line))
        line = line.replace("`", "").replace("*", "")
        lines.append(LOOSE_UNDERSCORE.sub("", line))
    return "\n".join(lines)


def is_abbreviation(word: str) -> bool:
    word = word.strip("([\"'").lower()
    return word in ABBREVIATIONS or bool(SINGLE_LETTERS.fullmatch(word))


def last_word(text: str, start: int, end: int) -> str:
    """The last white-space separated word of text[start:end], found by scanning back (not by splitting the segment)."""
    i = end
    while i > start and not text[i - 1].isspace():
        i -= 1
    return text[i:end]


def sentences(text: str) -> list[str]:
    """The text cut after each sentence end (. ! ? or … with closing quotes and brackets, then white space), except
    after an abbreviation. Each sentence keeps its trailing white space, so "".join(...) is the text."""
    parts: list[str] = []
    start = 0
    for m in END.finditer(text):
        if m.group(1) == "." and is_abbreviation(last_word(text, start, m.start())):
            continue
        parts.append(text[start : m.end()])
        start = m.end()
    if start < len(text):
        parts.append(text[start:])
    return parts
