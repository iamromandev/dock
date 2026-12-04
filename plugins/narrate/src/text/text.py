"""The text to speak: Markdown reduced to plain sentences, then cut into pieces the server accepts."""

import re

CHUNK = 400  # characters per request

FENCE = re.compile(r"^\s{0,3}(```|~~~)")
RULE = re.compile(r"^\s{0,3}([-*_])(\s*\1){2,}\s*$")
HEADING = re.compile(r"^\s{0,3}#{1,6}\s+(.*?)(\s+#+)?\s*$")
LIST = re.compile(r"^\s*([-*+]|\d+[.)])\s+")
SETEXT = re.compile(r"^\s{0,3}(=+|-+)\s*$")
DELIMITER = re.compile(r"^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$")
DEFINITION = re.compile(r"^\s{0,3}\[[^\]]+\]:\s*\S")
HIDDEN = re.compile(r"<!--.*?-->|<(script|style)\b.*?</\1\s*>|</?[A-Za-z][^<>]*>", re.DOTALL | re.IGNORECASE)
URL = r"\((?:[^()]|\([^()]*\))*\)"
QUOTE = re.compile(r"^\s*(>\s?)+")


def inline(line):
    line = re.sub(r"\[\^[^\]]*\]", "", line)  # footnote markers
    line = re.sub(r"!\[[^\]]*\]" + URL, "", line)  # images
    line = re.sub(r"\[([^\]]*)\]" + URL, r"\1", line)  # links keep their text
    line = re.sub(r"\[([^\]]*)\]\[[^\]]*\]", r"\1", line)  # reference links
    line = re.sub(r"<(https?|mailto):[^>]*>", "", line)  # autolinks
    line = re.sub(r"https?://\S+", "", line)  # bare URLs
    line = re.sub(r"`+([^`]*)`+", r"\1", line)  # inline code keeps its words
    line = re.sub(r"\*+|~~", "", line)
    line = re.sub(r"(?<!\w)_+|_+(?!\w)", "", line)
    return line


def speech_text(text, name):
    """The text to speak: .txt as is, .md without code, tables, images, links' URLs and markup."""
    if not name.lower().endswith(".md"):
        return text
    text = HIDDEN.sub("", text)  # comments, script and style blocks, tags (also over several lines)
    paragraphs: list[list[str]] = [[]]

    def flush():
        if paragraphs[-1]:
            paragraphs.append([])

    fence = None
    previous_blank = True
    in_list = False  # inside a list item: an indented paragraph after a blank line continues it
    in_table = False
    plain = False  # the previous line was plain paragraph text
    for raw in text.split("\n"):
        m = FENCE.match(QUOTE.sub("", raw))
        if fence:
            if m and m.group(1) == fence:
                fence = None
            continue
        if m:
            fence = m.group(1)
            flush()
            continue
        blank = not raw.strip()
        indented = raw.startswith(("    ", "\t"))
        was_blank, previous_blank = previous_blank, blank
        was_plain, plain = plain, False
        if blank:
            in_table = False
            flush()
            continue
        if indented and was_blank and not in_list and not LIST.match(raw):
            previous_blank = True  # more indented lines continue the code block
            continue
        if not indented and not LIST.match(raw):
            in_list = False
        if in_table or DEFINITION.match(raw):
            flush()
            continue
        if "|" in raw and DELIMITER.match(raw) and not raw.lstrip().startswith("|"):
            if was_plain:
                paragraphs[-1].pop()  # the header row
            flush()
            in_table = True
            continue
        if was_plain and SETEXT.match(raw):
            title = " ".join(paragraphs[-1]).strip()
            paragraphs[-1] = [title + "." if title and title[-1] not in ".!?:;,…" else title]
            flush()
            continue
        if raw.lstrip().startswith("|") or RULE.match(raw):
            flush()
            continue
        line = QUOTE.sub("", raw)
        heading = HEADING.match(line)
        if heading:
            flush()
            line = inline(heading.group(1)).strip()
            if line and line[-1] not in ".!?:;,…":
                line += "."
            paragraphs[-1].append(line)
            flush()
            continue
        if LIST.match(line):
            flush()
            line = LIST.sub("", line)
            in_list = True
        else:
            plain = True
        paragraphs[-1].append(inline(line))
    joined = (" ".join(" ".join(p).split()) for p in paragraphs)
    return "\n\n".join(p for p in joined if p)


PAUSES = "\uff0c\u3001,;\uff1b"  # where a long run without spaces (Chinese) is cut before a hard cut
SENTENCE_END = re.compile(r"(?<=[.!?…])\s+|(?<=[\u3002\uff01\uff1f\u0964])\s*")  # the CJK and Devanagari marks need no space after them


def split_long(sentence, limit):
    """A sentence over the limit: pieces at spaces; a word over the limit is cut after its last pause mark within the
    limit, else hard-split."""
    out: list[str] = []
    cur = ""
    for word in sentence.split():
        while len(word) > limit:
            if cur:
                out.append(cur)
                cur = ""
            cut = max(word.rfind(c, 0, limit) for c in PAUSES) + 1 or limit
            out.append(word[:cut])
            word = word[cut:]
        if cur and len(cur) + 1 + len(word) > limit:
            out.append(cur)
            cur = word
        else:
            cur = f"{cur} {word}" if cur else word
    if cur:
        out.append(cur)
    return out


def chunks(text, limit=CHUNK):
    """Pieces of at most `limit` characters: sentences packed greedily, never across a paragraph."""
    out: list[str] = []
    for paragraph in re.split(r"\n\s*\n", text):
        cur = ""
        for sentence in SENTENCE_END.split(" ".join(paragraph.split())):
            if not sentence:
                continue
            for piece in [sentence] if len(sentence) <= limit else split_long(sentence, limit):
                if cur and len(cur) + 1 + len(piece) > limit:
                    out.append(cur)
                    cur = piece
                else:
                    cur = f"{cur} {piece}" if cur else piece
        if cur:
            out.append(cur)
    return out
