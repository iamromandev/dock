"""Cutting files into passages of at most LIMIT characters. A passage's text is a piece of the file's own text
(subtitles are cleaned first), and its place says where to find it.

The files are not trusted: every regex here reads in linear time, and the readers yield their passages one by one,
so that whoever collects them can stop."""

import itertools
import re
from dataclasses import dataclass

from plugkit.cancel import Failure

LIMIT = 600  # characters of one passage
PLACE_LIMIT = 200  # characters of a heading shown as a place: it is copied into every passage under it
OVERLAP = 50  # words of a rolling caption that are looked for again in the next
NO_HEADING = "no heading"
VTT_TAG = re.compile(r"</?(c|v|b|i|u|ruby|rt|lang)(\.[\w.-]*)?(\s[^<>]*)?>|<\d{2}:\d{2}(:\d{2})?\.\d{3}>")
START = re.compile(r"(?<!\d)(?:(\d{1,4}):)?(\d{1,2}):(\d{2})[.,]\d+")
FENCE = re.compile(r" {0,3}(`{3,}|~{3,})")
HEADING = re.compile(r" {0,3}#{1,6}(?:[ \t]+(.*))?$")
PARAGRAPH = re.compile(r"(?:^[^\n]*\S[^\n]*(?:\n|\Z))++", re.M)  # possessive: no state is kept per line


@dataclass(frozen=True)
class Passage:
    file: str  # relative to the folder searched
    place: str  # '"Decisions"', "00:12:41", "line 12", "page 2" or "no heading"
    text: str


def decode(raw):
    """The text of a file's bytes: UTF-8 without a leading BOM, with LF newlines. Raises Failure."""
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise Failure("file is not UTF-8 text") from None
    return text.removeprefix("\ufeff").replace("\r\n", "\n").replace("\r", "\n")


def _cut(text, start, end):
    """The span start..end in spans of at most LIMIT characters, each cut at the last line end in the window, else
    the last sentence end, else the last space (each only past half the window), else at the end of the window."""
    while end - start > LIMIT:
        window = text[start:start + LIMIT]
        half = LIMIT / 2
        cut = window.rfind("\n")
        if cut <= half:
            cut = max((m.start() + 1 for m in re.finditer(r"[.!?]\s", window)), default=0)
        if cut <= half:
            cut = max((m.start() for m in re.finditer(r"\s", window)), default=0)
        cut = cut if cut > half else LIMIT
        yield start, start + len(window[:cut].rstrip())
        start += cut
        while start < end and text[start].isspace():
            start += 1
    if start < end:
        yield start, end


def _spans(text, start, end):
    """The spans of text[start:end]'s paragraphs, neighbours joined while together they stay within LIMIT."""
    joined = None
    for paragraph in PARAGRAPH.finditer(text, start, end):
        first = paragraph.start()
        for s, e in _cut(text, first, first + len(paragraph.group().rstrip())):
            if joined and e - joined[0] <= LIMIT:
                joined = (joined[0], e)
                continue
            if joined:
                yield joined
            joined = (s, e)
    if joined:
        yield joined


def _passage(shown, place, text):
    return [Passage(shown, place, text)] if any(c.isalnum() for c in text) else []


def _headed(title):
    if len(title) > PLACE_LIMIT:
        title = f"{title[:PLACE_LIMIT - 1]}…"
    return f'"{title}"' if title else NO_HEADING


def _title(line):
    """The words of a heading line, or None for any other line. Closing #s are dropped when a space is before them."""
    heading = HEADING.match(line)
    if not heading:
        return None
    body = (heading[1] or "").rstrip(" \t")
    opened = body.rstrip("#")
    if not opened or opened.endswith((" ", "\t")):
        body = opened
    return body.strip()


def _lines(text):
    """The lines of text.splitlines(keepends=True), without a list of them all."""
    for line in re.finditer(r"[^\n]*\n|[^\n]+\Z", text):
        yield from line[0].splitlines(keepends=True)


def _parts(text):
    """(title, start, end) of the text between headings, `#` lines inside code fences not counted."""
    title, start, offset, fence = "", 0, 0, ""
    for line in _lines(text):
        mark = FENCE.match(line)
        if fence:
            if mark and mark[1].startswith(fence) and not line[mark.end():].strip():
                fence = ""
        elif mark:
            fence = mark[1]
        elif (found := _title(line.rstrip("\n"))) is not None:
            yield title, start, offset
            title, start = found, offset + len(line)
        offset += len(line)
    yield title, start, offset


def _under(shown, title, text):
    """The passages of the text under a heading. The heading's own words are passages too when there are
    none, or when the place does not hold the whole heading: they could not be found otherwise."""
    place, found = _headed(title), False
    for s, e in _spans(text, 0, len(text)):
        for passage in _passage(shown, place, text[s:e]):
            found = True
            yield passage
    if not found or len(title) > PLACE_LIMIT:
        for s, e in _spans(title, 0, len(title)):
            yield from _passage(shown, place, title[s:e])


def markdown(shown, text):
    """Passages of a Markdown text; the place is the heading above."""
    for title, start, end in _parts(text):
        yield from _under(shown, title, text[start:end])


def plain(shown, text):
    """Passages of a plain text; the place is the line where each starts."""
    line, counted = 1, 0
    for s, e in _spans(text, 0, len(text)):
        line += text.count("\n", counted, s)  # from the last passage on: from the start would be quadratic
        counted = s
        yield from _passage(shown, f"line {line}", text[s:e])


def _blocks(text):
    """The pieces between blank lines, one by one."""
    start = 0
    for blank in re.finditer(r"\n[ \t]*\n", text):
        yield text[start:blank.start()]
        start = blank.end()
    yield text[start:]


def _new_words(before, cue):
    """`cue` without the words (at most OVERLAP) that it repeats from the end of `before`."""
    tail = before.rsplit(" ", OVERLAP)[-OVERLAP:]
    head = cue.split(" ", OVERLAP)[:OVERLAP]
    k = next((k for k in range(min(len(tail), len(head)), 1, -1) if tail[-k:] == head[:k]), 0)
    if not k:
        return cue
    rest = cue.split(" ", k)
    return rest[k] if len(rest) > k else ""


def _cues(text, vtt):
    """(start time, text) of each cue of an SRT or WebVTT text. A cue that repeats the one before is kept once."""
    at, before = "00:00:00", ""
    for block in _blocks(text):
        lines = [x for x in block.split("\n") if x.strip()]
        if not lines:
            continue
        if vtt and re.match(r"(WEBVTT|NOTE|STYLE|REGION)(\s|$)", lines[0]):
            if not (lines[0].startswith("WEBVTT") and any("-->" in x for x in lines)):
                continue
            lines = lines[1:]  # a cue right after the header line: drop the header only
        # lines before the first time line are the cue number or id; later time lines are cut-and-paste leftovers
        arrow = next((i for i, x in enumerate(lines) if "-->" in x), -1)
        if arrow >= 0 and (time := START.search(lines[arrow])):
            at = f"{int(time[1] or 0):02}:{int(time[2]):02}:{time[3]}"
        body = [x for x in lines[arrow + 1:] if "-->" not in x]
        if vtt:
            body = [VTT_TAG.sub("", x) for x in body]
        cue = " ".join(" ".join(body).split())
        if not cue or cue == before:
            continue
        new = _new_words(before, cue) if before else cue  # a rolling caption repeats the end of the one before
        before = cue
        if new:
            yield at, new


def subtitles(shown, text, vtt):
    """Passages of a subtitle text: cues joined with spaces; the place is the first cue's start time."""
    at, joined = "", ""
    for time, cue in _cues(text, vtt):
        for s, e in _cut(cue, 0, len(cue)):
            piece = cue[s:e]
            if joined and len(joined) + 1 + len(piece) <= LIMIT:
                joined += f" {piece}"
                continue
            yield from _passage(shown, at, joined)
            at, joined = time, piece
    yield from _passage(shown, at, joined)


def pages(shown, texts):
    """Passages of a document's pages, given as one text per page."""
    for number, text in enumerate(texts, 1):
        for s, e in _spans(text, 0, len(text)):
            yield from _passage(shown, f"page {number}", text[s:e])


def sections(shown, items):
    """Passages of (heading, text) pairs; neighbours under one heading are joined."""
    for title, group in itertools.groupby(items, key=lambda item: item[0]):
        yield from _under(shown, title, "\n\n".join(body for _, body in group))
