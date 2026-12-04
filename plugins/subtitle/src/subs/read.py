"""Reads SRT and WebVTT into cues and writes a clean copy for ffmpeg. Pure Python, no ffmpeg."""

import re
from dataclasses import dataclass
from pathlib import Path

MAX_BYTES = 5_000_000
MAX_CUES = 20_000

MAX_MS = 24 * 3600 * 1000  # no cue may start or end past 24 hours

TIME = re.compile(r"(?:(\d{1,3}):)?(\d{1,2}):(\d{2})[.,](\d{1,3})")
TAGS = re.compile(r"</?[A-Za-z][^<>]*>")
OVERRIDES = re.compile(r"\{[^}]*\}")  # ASS override blocks: libass would obey {\fs200} or {\pos()} in SRT text
SKIPPED = re.compile(r"(?:NOTE|STYLE|REGION)(?:\s|$)")
BASIC_TAG = re.compile(r"</?[biu]>")
VTT_TOKENS = re.compile(r"</?[biu]>|</?[A-Za-z][^<>]*>|&|<")  # a basic tag to keep, any other tag to drop, a bare & or <


class SubsError(Exception):
    pass


@dataclass(frozen=True)
class Cue:
    start_ms: int
    end_ms: int
    text: str


def decode(data):
    """UTF-16 when there is a LE or BE BOM, else UTF-8 (BOM optional), else Windows-1252 with undefined bytes replaced."""
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return data.decode("utf-16")
        except UnicodeDecodeError:
            pass
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


def millis(text, name, number):
    match = TIME.fullmatch(text.strip())
    if not match:
        raise SubsError(f"{name}: line {number}: bad timestamp {text.strip()[:40]!r}")
    h, m, s, ms = match.groups()
    return ((int(h or 0) * 60 + int(m)) * 60 + int(s)) * 1000 + int(ms.ljust(3, "0"))


def cue_starts(lines, j):
    """True when line j begins a cue: a timing line, or a number followed by one."""
    if j >= len(lines):
        return False
    return "-->" in lines[j] or (lines[j].strip().isdigit() and j + 1 < len(lines) and "-->" in lines[j + 1])


def block_end(lines, i):
    """The end of the block that starts at line i. An empty line ends it; so does a whitespace-only line when the next
    non-blank line starts a cue. A whitespace-only line anywhere else is part of the text."""
    while i < len(lines) and lines[i] != "":
        if not lines[i].strip():
            j = i
            while j < len(lines) and not lines[j].strip():
                j += 1
            if j >= len(lines) or lines[j] == "" or cue_starts(lines, j):
                return i
        i += 1
    return i


def parse(text, name):
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    cues = []
    i = 0
    while i < len(lines):
        if not lines[i].strip():
            i += 1
            continue
        start = i
        i = block_end(lines, i)
        block = lines[start:i]
        if SKIPPED.match(block[0]):
            continue
        arrow = next((k for k, line in enumerate(block) if "-->" in line), None)
        if arrow is None:  # the WEBVTT header or a stray number
            continue
        number = start + arrow + 1
        left, _, right = block[arrow].partition("-->")
        a = millis(left, name, number)
        b = millis(right.strip().split(" ", 1)[0].split("\t", 1)[0], name, number)
        if a > MAX_MS or b > MAX_MS:
            raise SubsError(f"{name}: line {number}: a cue time is past 24 hours")
        if b < a:
            raise SubsError(f"{name}: line {number}: the cue ends before it starts")
        body = "\n".join(block[arrow + 1:]).strip()
        if body:
            cues.append(Cue(a, b, body))
            if len(cues) > MAX_CUES:
                raise SubsError(f"{name} has more than {MAX_CUES} cues")
    if not cues:
        raise SubsError(f"{name} has no subtitle cues with text")
    return cues


def load(path):
    """(kind, cues) of an .srt or .vtt file; SubsError when it is too big or holds no cues or a bad timestamp."""
    path = Path(path)
    name = path.name
    kind = path.suffix.lower().lstrip(".")
    if kind not in ("srt", "vtt"):
        raise SubsError(f"{name} is not an .srt or .vtt file")
    try:
        with open(path, "rb") as f:
            data = f.read(MAX_BYTES + 1)
    except OSError as e:
        raise SubsError(f"cannot read {name}: {e.strerror or e}") from None
    if len(data) > MAX_BYTES:
        raise SubsError(f"{name} is over {MAX_BYTES} bytes")
    return kind, parse(decode(data), name)


def stamp(ms, sep):
    s, ms = divmod(ms, 1000)
    m, s = divmod(s, 60)
    h, m = divmod(m, 60)
    return f"{h:02d}:{m:02d}:{s:02d}{sep}{ms:03d}"


def clean(text):
    """Text for burning: no {override} blocks, no HTML-like tags, no stray braces (they become parentheses)."""
    return OVERRIDES.sub("", TAGS.sub("", text)).replace("{", "(").replace("}", ")")


def escape(text):
    """SRT text as WebVTT: <b>, <i> and <u> stay, other tags are dropped, a bare & or < is escaped."""
    def token(match):
        t = match.group(0)
        if t == "&":
            return "&amp;"
        if t == "<":
            return "&lt;"
        return t if BASIC_TAG.fullmatch(t) else ""
    return VTT_TOKENS.sub(token, text)


def write(cues, kind, folder, burn=False, escape_text=False):
    """Writes subs.<kind> in `folder` as clean UTF-8 and returns its path. For burning, every tag and {override} is removed.
    `escape_text` makes SRT text valid WebVTT."""
    sep = "," if kind == "srt" else "."
    out = ["WEBVTT\n"] if kind == "vtt" else []
    for n, cue in enumerate(cues, 1):
        text = clean(cue.text) if burn else escape(cue.text) if escape_text else cue.text
        out.append(f"{n}\n" if kind == "srt" else "")
        out[-1] += f"{stamp(cue.start_ms, sep)} --> {stamp(cue.end_ms, sep)}\n{text}\n"
    path = Path(folder) / f"subs.{kind}"
    path.write_text("\n".join(out), encoding="utf-8")
    return path
