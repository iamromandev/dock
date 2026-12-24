"""What the user sees: the screen text and the saved Markdown. Text from files loses its control characters, and
in the saved file nothing outside a code fence can make a link, an image or HTML."""

import re
import unicodedata

MARKER = "<!-- saved by dock find -->"  # first line of a saved result
NOTHING = "No passages match the query."
BIDI = dict.fromkeys([0x061C, 0x200E, 0x200F, *range(0x202A, 0x202F), *range(0x2066, 0x206A)])
ACTIVE = re.compile(r"[\\\[\]<&@]|:(?=//)|(?<=mailto):|(?<=www)\.", re.I)  # what a backslash makes plain


def clean(text):
    """`text` without control characters (newline and tab stay) and without the bidirectional controls."""
    return "".join(c for c in text.translate(BIDI) if c in "\n\t" or unicodedata.category(c) != "Cc")


def one_line(text):
    """`text` as one clean line: a file name may hold newlines."""
    return clean(" ".join(text.split("\n")))


def _plain(text):
    return ACTIVE.sub(r"\\\g<0>", " ".join(one_line(text).split()))


def screen(passages):
    """The results as shown in the terminal."""
    blocks = []
    for number, passage in enumerate(passages, 1):
        body = clean(passage.text).replace("\n", "\n   ")
        blocks.append(f"{number}. {one_line(passage.file)}, {one_line(passage.place)}\n   {body}\n")
    return "\n".join(blocks) if blocks else f"{NOTHING}\n"


def document(query, passages):
    """The saved Markdown: the marker line, the query and the results, each passage in a code fence."""
    parts = [MARKER, f"Query: {_plain(query)}"]
    for number, passage in enumerate(passages, 1):
        body = clean(passage.text)
        fence = "`" * max([3, *(len(run) + 1 for run in re.findall(r"`+", body))])
        parts.append(f"## {number}. {_plain(passage.file)}, {_plain(passage.place)}\n\n{fence}\n{body}\n{fence}")
    if not passages:
        parts.append(NOTHING)
    return "\n\n".join(parts) + "\n"
