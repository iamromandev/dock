"""The model's answer, cleaned, and the entry it becomes. The answer is not trusted: whatever it holds, the entry
stays under its own heading as plain text, short enough for `find` to keep it in one passage."""

import json
import re
import unicodedata
from dataclasses import dataclass

DESCRIPTION = 280  # characters; with KEYWORDS, TEXT and the labels an entry is under 600
KEYWORDS = 150  # of all of them, as written
TEXT = 120
MOST_KEYWORDS, FEWEST_KEYWORDS, FEWEST_WORDS = 10, 3, 3
LATIN_SHARE = 0.8  # of the letters of description and keywords, else the answer is not English
QUOTES = "\"'\u201c\u201d\u2018\u2019\u00ab\u00bb\u201e\u201a\u300c\u300d\u300e\u300f"  # straight, curly, angled, CJK
MARKS = str.maketrans({"`": "'", "[": "(", "]": ")", "<": None, ">": None, "*": None})
NUMBERED = re.compile(r"\d{1,9}[.)](?=\s|$)")  # "1. one" would start a list


@dataclass(frozen=True)
class Entry:
    description: str
    keywords: tuple[str, ...]
    text: str


def _line(value):
    """`value` as one line without the marks of a link, an image, code or HTML."""
    # control, format (bidirectional, zero width) and half characters
    text = "".join(" " if unicodedata.category(c) in ("Cc", "Cf", "Cs") else c for c in value)
    return " ".join(text.translate(MARKS).split())


def _cut(text, most):
    if len(text) <= most:
        return text
    space = text.rfind(" ", 0, most)
    return text[:space if space > 0 else most - 1] + "…"


def plain(value, most):
    """`value` as one line of plain text of at most `most` characters: no heading, list, fence, link, image or HTML. Only
    for what starts a line: "-20 °C" would lose its sign."""
    text, start = _line(value), 0
    while start < len(text):
        number = NUMBERED.match(text, start)
        if number:
            start = number.end()
        elif text[start].isalnum() or text[start] in QUOTES:
            break
        else:
            start += 1
    return _cut(text[start:], most)


def _keywords(values):
    """The different keywords, as many as fit: whole ones are dropped from the end."""
    found, seen, length = [], set(), -2  # no comma before the first
    for value in values:
        for part in re.split("[,\uff0c\u3001]", value):  # one with commas would be read as several
            word = _cut(_line(part), KEYWORDS + 1)
            if word.casefold() in seen or not any(c.isalnum() for c in word):
                continue
            length += len(word) + 2
            if length > KEYWORDS or len(found) == MOST_KEYWORDS:
                return tuple(found)
            seen.add(word.casefold())
            found.append(word)
    return tuple(found)


def _english(text):
    letters = [c for c in text if c.isalpha()]
    latin = sum(unicodedata.name(c, "").startswith(("LATIN", "FULLWIDTH LATIN")) for c in letters)
    return latin >= LATIN_SHARE * len(letters)


def parse(content):
    """The answer as an Entry, or None if it has to be asked for again."""
    try:
        answer = json.loads(content)
    except (TypeError, ValueError, RecursionError):
        return None
    if not isinstance(answer, dict):
        return None
    description, keywords, text = (answer.get(name) for name in ("description", "keywords", "text"))
    if not (isinstance(description, str) and isinstance(text, str) and isinstance(keywords, list)
            and all(isinstance(word, str) for word in keywords)):
        return None
    description, keywords = plain(description, DESCRIPTION), _keywords(keywords)
    words = sum(any(c.isalpha() for c in word) for word in description.split())
    if words < FEWEST_WORDS or len(keywords) < FEWEST_KEYWORDS or not _english(description + "".join(keywords)):
        return None
    return Entry(description, keywords, _cut(_line(text), TEXT))


def markdown(shown, entry):
    """The entry under the image's name, in which a line break must not end the heading, nor a link or HTML come out."""
    name = " ".join(line for line in shown.splitlines() if line)
    for mark, escaped in (("\\", "\\\\"), ("<", "\\<"), ("](", "]\\(")):  # the backslash first
        name = name.replace(mark, escaped)
    parts = [f"## {name}", entry.description, f"Keywords: {', '.join(entry.keywords)}"]
    if entry.text:
        parts.append(f"Text: {entry.text}")
    return "\n\n".join(parts) + "\n"
