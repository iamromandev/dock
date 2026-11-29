"""SRT and WebVTT files as a list of blocks: cues (index line, timing line, text lines) and blocks copied as
they are. Only the text lines of a cue are ever translated, so numbers, timings and layout come back unchanged."""

import re
from dataclasses import dataclass, field

from dock_plugin.cancel import Failure

BATCH = 40  # cues sent in one call
SRT_TIME = re.compile(r"\d{1,3}:\d{2}:\d{2}[,.]\d{3}[ \t]+-->[ \t]+\d{1,3}:\d{2}:\d{2}[,.]\d{3}[ \t]*")
VTT_TIME = re.compile(r"(\d{1,3}:)?\d{2}:\d{2}\.\d{3}[ \t]+-->[ \t]+(\d{1,3}:)?\d{2}:\d{2}\.\d{3}([ \t].*)?")
VTT_COPIED = re.compile(r"(NOTE|STYLE|REGION)(\s|$)")
EOL = r"(?:\r\n|\n|\r(?!\n))"
SPLIT = re.compile(rf"({EOL}(?:[ \t]*{EOL})+)")  # a blank line run, kept so render restores it
MARKER = re.compile(r"^\[\[(\d{1,9})\]\][ \t]*$", re.M)
LOOKALIKE = re.compile(r"^\\*\[\[\d+\]\][ \t]*$")  # a text line the reply could mistake for a marker
LINES = re.compile(f"({EOL})")


class Mismatch(Exception):
    """The model's reply does not hold the numbered cues it was sent."""


@dataclass
class Cue:
    index: str | None  # the id or number line, if any
    timing: str
    lines: list[str]
    tail: str  # the blank lines after the cue (or the end of the file)
    ends: list[str] = field(default_factory=list)  # the line ending after each line of the block but the last

    @property
    def sendable(self):
        return any(x.strip() for x in self.lines)


@dataclass
class Raw:
    """A block copied as it is: the WEBVTT header, NOTE, STYLE and REGION blocks, empty blocks."""

    text: str
    tail: str


@dataclass
class Doc:
    bom: str
    nl: str  # the first line ending of the file: the one a line added by a translation gets
    items: list[Cue | Raw] = field(default_factory=list)


def parse(text, vtt, name):
    """The blocks of an SRT or WebVTT text. Raises Failure naming the file and the cue when a timing is wrong."""
    bom = "\ufeff" if text.startswith("\ufeff") else ""
    text = text.removeprefix("\ufeff")
    first = re.search(EOL, text)
    body = text.rstrip("\r\n")
    end = text[len(body):]
    parts = SPLIT.split(body)  # blocks at even positions, the blank runs between them at odd ones
    doc = Doc(bom, first.group() if first else "\n")
    pattern = VTT_TIME if vtt else SRT_TIME
    number = 0
    for i in range(0, len(parts), 2):
        block = parts[i]
        tail = parts[i + 1] if i + 1 < len(parts) else end
        pieces = LINES.split(block)  # lines at even positions, their endings at odd ones
        lines, ends = pieces[0::2], pieces[1::2]
        if not block.strip():
            doc.items.append(Raw(block, tail))
            continue
        if vtt and i == 0 and lines[0].startswith("WEBVTT"):
            if not any("-->" in x for x in lines):
                doc.items.append(Raw(block, tail))
                continue
            doc.items.append(Raw(lines[0], ends[0]))  # a cue right after the header line
            lines, ends = lines[1:], ends[1:]
        elif vtt and VTT_COPIED.match(block):
            doc.items.append(Raw(block, tail))
            continue
        number += 1
        at = next((k for k in (0, 1) if k < len(lines) and pattern.fullmatch(lines[k])), None)
        if at is None:
            kind = ".vtt" if vtt else ".srt"
            raise Failure(f"{name} is not a valid {kind} (cue {number})")
        doc.items.append(Cue(lines[0] if at else None, lines[at], lines[at + 1:], tail, ends))
    return doc


def render(doc):
    out = []
    for item in doc.items:
        if isinstance(item, Raw):
            out.append(item.text + item.tail)
            continue
        parts = ([] if item.index is None else [item.index]) + [item.timing, *item.lines]
        text = parts[0]
        for k, part in enumerate(parts[1:]):  # a line the translation added gets the cue's last ending
            text += (item.ends[k] if k < len(item.ends) else item.ends[-1] if item.ends else doc.nl) + part
        out.append(text + item.tail)
    return doc.bom + "".join(out)


def format_batch(numbered):
    """The text sent to the model: "[[n]]" and the cue's lines, blocks separated by a blank line."""
    return "\n\n".join(f"[[{n}]]\n" + "\n".join(escape(x) for x in cue.lines) for n, cue in numbered)


def escape(line):
    """A line that looks like a marker (or like an escaped one) gets a backslash in front."""
    return "\\" + line if LOOKALIKE.match(line) else line


def unescape(line):
    return line[1:] if LOOKALIKE.match(line) and line.startswith("\\") else line


def parse_batch(reply, numbers):
    """{n: translated lines} of a reply. Raises Mismatch unless it holds exactly `numbers`, each once, each with text."""
    marks = list(MARKER.finditer(reply))
    if not marks or reply[:marks[0].start()].strip():
        raise Mismatch()
    found = {}
    for m, nxt in zip(marks, [*marks[1:], None], strict=True):
        n = int(m.group(1))
        lines = [x for x in reply[m.end():nxt.start() if nxt else len(reply)].split("\n") if x.strip()]
        if n in found or not lines:
            raise Mismatch()
        found[n] = [unescape(x) for x in lines]
    if sorted(found) != sorted(numbers):
        raise Mismatch()
    return found
