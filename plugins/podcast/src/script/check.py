"""The two-host script: what a good one is (LENGTHS, MAX_TURN), parsing the model's answer, and the script file
(render and read_file round-trip; read_file is the seam for reading a script back)."""

import re

HOSTS = ("A", "B")
MAX_TURN = 400  # characters in one turn (the narrate client splits longer text, but a turn should be one breath)
# length -> (min words, max words, target turns); words are counted over the text of all turns
LENGTHS = {"short": (450, 800, 24), "medium": (1200, 1900, 60)}
TURN = re.compile(r"(A|B):\s*(.+)")
FENCE = re.compile(r"```[\w+-]*")
LEAD_IN = re.compile(r"(here\b|here's\b|sure\b|certainly\b|of course\b|okay\b|ok\b|absolutely\b)", re.IGNORECASE)
TITLE = "# Podcast: "
MAX_SCRIPT_TURNS = 200  # turns in a script file given with --from-script
MAX_SCRIPT_WORDS = 2500  # words in a script file (above medium's 1900)


class Invalid(Exception):
    """A script that breaks a rule; `rule` is one of format, one host, balance, turn too long, too short, too long,
    too many turns, too many words. `line` is the line of a script file that broke the format rule, if known."""

    def __init__(self, rule, line=None):
        super().__init__(rule)
        self.rule = rule
        self.line = line


def words(turns):
    return sum(len(text.split()) for _, text in turns)


def trimmed(text):
    """The non-blank lines of `text` without a leading or trailing code fence line or a leading lead-in line."""
    rows = [x.strip() for x in text.split("\n") if x.strip()]
    if rows and FENCE.fullmatch(rows[0]):
        rows = rows[1:]
    if rows and rows[-1] == "```":
        rows = rows[:-1]
    if rows and LEAD_IN.match(rows[0]) and not TURN.fullmatch(rows[0]):
        rows = rows[1:]
        if rows and FENCE.fullmatch(rows[0]):  # a fence after the lead-in
            rows = rows[1:]
    return rows


def build(pairs):
    """The checked turns of (host, text) pairs. Raises Invalid for format, one host and turn too long only."""
    turns = []
    for host, text in pairs:
        text = " ".join(text.split())
        if not text.isprintable() or not any(c.isalnum() for c in text):  # a control or zero-width character, or nothing to say
            raise Invalid("format")
        turns.append((host, text))
    if not turns or turns[0][0] != "A":
        raise Invalid("format")
    if {h for h, _ in turns} != set(HOSTS):
        raise Invalid("one host")
    if any(len(t) > MAX_TURN for _, t in turns):
        raise Invalid("turn too long")
    return turns


def turns_of(text):
    """The (host, text) turns of the model's `text`, with its lead-in and fence lines dropped."""
    pairs = []
    for row in trimmed(text):
        m = TURN.fullmatch(row)
        if m is None:
            raise Invalid("format")
        pairs.append((m.group(1), m.group(2)))
    return build(pairs)


def parse(text, length="short"):
    """The turns [(host, text)] of the model's dialogue, or Invalid(rule)."""
    turns = turns_of(text)
    if 3 * min(sum(h == x for h, _ in turns) for x in HOSTS) < len(turns):
        raise Invalid("balance")  # each host speaks at least a third of the turns
    low, high, _ = LENGTHS[length]
    count = words(turns)
    if count < low:
        raise Invalid("too short")
    if count > high:
        raise Invalid("too long")
    return turns


def render(title, turns):
    """The script file: a title line, a blank line, one `A: …` or `B: …` line per turn."""
    return f"{TITLE}{title}\n\n" + "".join(f"{host}: {text}\n" for host, text in turns)


def read_file(text):
    """(title, turns) of a script file made by render, read strictly: the exact title line, then blank lines and
    turn lines only (no lead-in or fence is dropped). Word counts are not checked against a length, so an edited
    script is accepted up to MAX_SCRIPT_TURNS and MAX_SCRIPT_WORDS. Raises Invalid."""
    first, *rest = text.split("\n")
    if not first.startswith(TITLE):
        raise Invalid("format", 1)
    pairs = []
    for number, row in enumerate(rest, 2):
        if not row.strip():
            continue
        m = TURN.fullmatch(row)
        if m is None:
            raise Invalid("format", number)
        pairs.append((m.group(1), m.group(2)))
    turns = build(pairs)
    if len(turns) > MAX_SCRIPT_TURNS:
        raise Invalid("too many turns")
    if words(turns) > MAX_SCRIPT_WORDS:
        raise Invalid("too many words")
    return first[len(TITLE):], turns
