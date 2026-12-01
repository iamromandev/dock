"""Markdown (and the raw HTML tables the server sends) to plain text.

The server's output is untrusted, so every step is linear: tables are found by scanning, and lines over LONG
characters skip the rules whose regexes can backtrack."""

import html
import re

LONG = 2000  # characters; a longer line only loses its inline formatting rules
TABLE_OPEN = re.compile(r"<table\b", re.I)
TABLE_CLOSE = re.compile(r"</table\s*>", re.I)
GAP = re.compile(r">\s+<")
CELL_END = re.compile(r"</t[dh]\s*>", re.I)
ROW_END = re.compile(r"</tr\s*>|<br\s*/?>", re.I)
TAG = re.compile(r"<(?:/?[A-Za-z][^<>]*|!--.{0,2000}?--)>", re.S)  # a real tag or comment, not "a < b and c > d"
IMAGE = re.compile(r"!\[([^\]\[]{0,300})\]\([^)]{0,300}\)")  # bounded, so a run of "[" costs nothing
LINK = re.compile(r"\[([^\]\[]{0,300})\]\([^)]{0,300}\)")
HEADING = re.compile(r"^\s{0,3}#{1,6}\s+")
QUOTE = re.compile(r"^(\s*>)+\s?")
ITEM = re.compile(r"^\s*(?:[-*+]|\d{1,3}[.)])\s+")  # at most 3 digits: "2019) results" is text
SEPARATOR = re.compile(r"^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$")
ESCAPE = re.compile(r"\\([\\`*_{}\[\]()#+\-.!|~<>])")
HIDDEN = 0xF000  # an escaped character is parked at HIDDEN + its code while the rules run
EMPHASIS = [re.compile(p) for p in (
    r"\*\*(.{1,200}?)\*\*", r"(?<!\w)__(.{1,200}?)__(?!\w)", r"~~(.{1,200}?)~~",
    r"(?<![*\w])\*(?!\s)(.{1,200}?)(?<!\s)\*(?![*\w])", r"(?<!\w)_(?!\s)(.{1,200}?)(?<!\s)_(?!\w)")]
CODE = re.compile(r"(`{1,2})([^`]{0,300})\1")


def join_tables(text):
    """Removes the whitespace between tags in each <table>...</table>; an unclosed <table> is left alone."""
    out = []
    pos = 0
    while (start := TABLE_OPEN.search(text, pos)) and (end := TABLE_CLOSE.search(text, start.start())):
        out.append(text[pos:start.start()])
        out.append(GAP.sub("><", text[start.start():end.end()]))
        pos = end.end()
    out.append(text[pos:])
    return "".join(out)


def html_to_text(text):
    text = CELL_END.sub("  ", join_tables(text))
    text = ROW_END.sub("\n", text)
    return html.unescape(TAG.sub("", text))  # unescape last so "&lt;" cannot turn into a tag to strip


def line_to_text(line):
    if line.strip().startswith("```"):
        return None
    short = len(line) <= LONG
    if short and SEPARATOR.match(line) and "|" in line:
        return None
    line = ESCAPE.sub(lambda m: chr(HIDDEN + ord(m.group(1))), line)
    m = HEADING.match(line)
    if m:
        line = line[m.end():].rstrip()
        bare = line.rstrip("#")
        if bare != line and bare[-1:].isspace():
            line = bare.rstrip()
    else:
        line = ITEM.sub("", QUOTE.sub("", line))
    if line.strip().startswith("|") and line.strip().endswith("|"):
        line = "  ".join(c.strip() for c in line.strip().strip("|").split("|"))
    if short:
        line = LINK.sub(r"\1", IMAGE.sub(r"\1", line))
        line = CODE.sub(r"\2", line)
        for pattern in EMPHASIS:
            line = pattern.sub(r"\1", line)
    return line.translate({HIDDEN + c: c for c in range(128)}).rstrip()


def to_text(markdown):
    lines = (line_to_text(line) for line in html_to_text(markdown).splitlines())
    text = "\n".join(line for line in lines if line is not None)
    return re.sub(r"\n{3,}", "\n\n", text).strip()
