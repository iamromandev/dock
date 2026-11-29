"""Markdown for the model: the parts that must not change (code, URLs, tags, front matter) are swapped for
placeholders before the text is sent and put back, byte for byte, in the answer. Also the cutting of a masked
text into parts that fit one call."""

import re
from bisect import bisect_left

from .subs import Mismatch
from .text import chunk, fits

PLACEHOLDER = re.compile(r"⟦(\d+)⟧")
ATOM = ""  # stands for a placeholder while a long line is cut, so no cut lands inside one


def nested(depth):
    """A regex for text without a newline in which parentheses nest `depth` levels deep."""
    inner = r"[^()\n]*"
    for _ in range(depth):
        inner = rf"(?:[^()\n]|\({inner}\))*"
    return inner


FRONT_MATTER = re.compile(r"\A---[ \t]*\n.*?\n---[ \t]*(?=\n|\Z)", re.S)
FENCE = re.compile(r"^[ \t>]*(?:(?:[-*+]|\d+[.)])[ \t]+)?(?P<f>`{3,}(?=[^`\n]*$)|~{3,})[^\n]*"
                   r"(?:\n.*?^[ \t>]*(?P=f)[`~]*[ \t]*$|\n.*\Z|\Z)", re.M | re.S)
INLINE_CODE = re.compile(r"(?<![`\\])(`+)(?!`)(?:(?!\n[ \t]*\n).)+?(?<!`)\1(?!`)", re.S)
AUTOLINK = re.compile(r"<(?:https?|ftp|mailto):[^<>\s]+>")
REFERENCE = re.compile(r"^ {0,3}\[[^\]\n]+\]:[ \t]*(?P<t><[^>\n]*>|\S+)", re.M)
LINK_TARGET = re.compile(r"(?<=\])\(" + nested(3) + r"\)")
HTML = re.compile(r"<!--.*?-->|</?[A-Za-z][A-Za-z0-9-]*(?:\s+[^\s\"'<>/=]+(?:\s*=\s*(?:\"[^\"]*\"|'[^']*'|[^\s\"'=<>`]+))?)*"
                  r"\s*/?>", re.S)
LITERAL = re.compile(r"⟦\d+⟧|")  # text that looks like a placeholder
LIST_ITEM = re.compile(r"\s*(?:[-*+]|\d+[.)])\s")
BLANK_RUN = re.compile(r"(\n(?:[ \t]*\n)+)")


def line_ending(text):
    return "\r\n" if "\r\n" in text else "\n"


def mask(text):
    """(text with placeholders and LF newlines, the spans they stand for). Every span holds the original text,
    CRLF included; patterns are matched against the original, the most specific first."""
    crlf = [m.start() - i for i, m in enumerate(re.finditer("\r\n", text))]  # where each CRLF's LF sits once folded
    norm = text.replace("\r\n", "\n")
    used = bytearray(len(norm))
    found = []

    def take(a, b):
        if b > a and not any(used[a:b]):
            used[a:b] = b"\1" * (b - a)
            found.append((a, b))

    def scan(pattern):
        for m in pattern.finditer(norm):
            take(*(m.span("t") if "t" in pattern.groupindex else m.span()))

    scan(FRONT_MATTER)
    scan(FENCE)
    for a, b in indented_code(norm, used):
        take(a, b)
    for pattern in (INLINE_CODE, AUTOLINK, REFERENCE, LINK_TARGET, HTML, LITERAL):
        scan(pattern)
    found.sort()
    masked, spans, at = [], [], 0
    for a, b in found:
        masked.append(norm[at:a])
        masked.append(f"⟦{len(spans)}⟧")
        spans.append(text[a + bisect_left(crlf, a):b + bisect_left(crlf, b)])
        at = b
    masked.append(norm[at:])
    return "".join(masked), spans


def indented_code(text, used):
    """The (start, end) of each run of lines indented by 4 spaces or a tab that starts a block (after a blank line or
    at the start, and not under a list item), skipping text already taken."""
    runs, start, end, pos = [], None, 0, 0
    after_blank, before = True, ""
    for line in text.split("\n"):
        a, b = pos, pos + len(line)
        pos = b + 1
        if used[a:a + 1] == b"\1":  # inside a fence or front matter
            if start is not None:
                runs.append((start, end))
                start = None
            after_blank, before = False, "x"
            continue
        blank = not line.strip()
        code = line.startswith(("    ", "\t")) and not blank
        if start is not None and not code and not blank:
            runs.append((start, end))
            start = None
        if code and (start is not None or (after_blank and not LIST_ITEM.match(before))):
            if start is None:
                start = a
            end = b
        after_blank = blank
        if not blank:
            before = line
    if start is not None:
        runs.append((start, end))
    return runs


def unmask(masked, spans, expected=None, eol="\n"):
    """`masked` with every placeholder replaced by its span and its own newlines turned into `eol`. `expected`
    (default: all spans) lists the numbers that must each appear exactly once. Raises Mismatch."""
    found = [int(n) for n in PLACEHOLDER.findall(masked)]
    wanted = range(len(spans)) if expected is None else expected
    if sorted(found) != sorted(wanted) or any(n >= len(spans) for n in found):
        raise Mismatch()
    pieces = PLACEHOLDER.split(masked)  # text at even positions, placeholder numbers at odd ones
    return "".join(spans[int(x)] if i % 2 else x.replace("\n", eol) for i, x in enumerate(pieces))


def units(body):
    """(text, separator after it) pieces of `body` that each fit one call: its blocks (cut at blank lines), a block that
    is too long as its lines, a line that is too long as pieces that never split a placeholder."""
    pieces = BLANK_RUN.split(body)  # blocks at even positions, the separators after them at odd ones
    out = []
    for i in range(0, len(pieces), 2):
        block, sep = pieces[i], pieces[i + 1] if i + 1 < len(pieces) else ""
        if fits(block):
            out.append((block, sep))
            continue
        lines = block.split("\n")
        for j, line in enumerate(lines):
            after = sep if j == len(lines) - 1 else "\n"
            if fits(line):
                out.append((line, after))
            else:
                cuts = long_line(line)
                out.extend((x, " ") for x in cuts[:-1])
                out.append((cuts[-1], after))
    return out


def cut(masked):
    """(head, parts, seps, tail) of a masked text: the blank lines at its start, the parts to send (each fits one call,
    cut at blank lines where it can), the exact separators between parts, and the whitespace at its end. Leading
    indentation is kept."""
    lead = re.match(r"(?:[ \t]*\n)*", masked)
    head = lead.group() if lead else ""
    body = masked[len(head):].rstrip()
    tail = masked[len(head) + len(body):]
    parts, seps, current, current_sep = [], [], None, ""
    for text, sep in units(body):
        if current is None:
            current = text
        elif fits(current + current_sep + text):
            current += current_sep + text
        else:
            parts.append(current)
            seps.append(current_sep)
            current = text
        current_sep = sep
    if current is not None:
        parts.append(current)
    return head, parts, seps, tail


def long_line(line):
    """A line too long for one call, cut by text.chunk with each placeholder kept whole."""
    holders = iter(PLACEHOLDER.findall(line))
    return [re.sub(ATOM, lambda m: f"\u27e6{next(holders)}\u27e7", part) for part in chunk(PLACEHOLDER.sub(ATOM, line))]
