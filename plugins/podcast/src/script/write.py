"""The model's two stages: key points from the source, then the dialogue from the points (one retry)."""

from plugkit.cancel import Failure
from script import check, prompts
from text.source import chunk, fits

MAX_CHUNKS = 100  # parts of the source: an answer is at most 25 lines (about 5000 characters), so three fit one
# merge call and 100 parts merge in five rounds (100 -> 34 -> 12 -> 4 -> 2 -> 1)
MAX_ROUNDS = 5  # rounds of merging key points before giving up

# how a failed rule reads in "the model's script <phrase> twice"
PHRASES = {
    "format": "was not in the A:/B: format",
    "one host": "had only one host",
    "balance": "let one host talk far more than the other",
    "turn too long": "had a turn that was too long",
    "too short": "was too short",
    "too long": "was too long",
}


def groups(notes):
    """`notes` cut in order into groups whose joined text fits one call (a note that does not fit stays alone)."""
    out: list[list[str]] = []
    for note in notes:
        if out and fits("\n\n".join([*out[-1], note])):
            out[-1].append(note)
        else:
            out.append([note])
    return out


def write_script(text, length, ask, tick):
    """The turns [(host, text)] of a dialogue about `text`. `ask(system, text)` returns one model answer;
    `tick(done, total)` tells progress. Raises Failure when the source has over MAX_CHUNKS parts, when the key
    points do not merge into one call within MAX_ROUNDS, or when the dialogue breaks a rule twice."""
    parts = chunk(text)
    if len(parts) > MAX_CHUNKS:
        raise Failure(f"the source is too long: it makes {len(parts)} parts and the limit is {MAX_CHUNKS}")
    total = len(parts) + 1  # the merges are added as they are planned; the retry, if any, is not counted
    done = 0
    notes = []
    for part in parts:
        notes.append(ask(prompts.POINTS, part).strip())
        done += 1
        tick(done, total)
    rounds = 0
    while len(notes) > 1:
        if rounds == MAX_ROUNDS:
            raise Failure("the key points of the source are too long to merge")
        batches = groups(notes)
        if len(batches) == len(notes):  # nothing fits together: merging would go on forever
            raise Failure("the key points of the source are too long to merge")
        total += len(batches)
        merged = []
        for batch in batches:
            merged.append(ask(prompts.MERGE, "\n\n".join(batch)).strip())
            done += 1
            tick(done, total)
        notes = merged
        rounds += 1
    points = notes[0]
    if not points:
        raise Failure("the model found nothing to talk about")
    system = prompts.dialogue(length)
    answer = ask(system, points)
    try:
        turns = check.parse(answer, length)
    except check.Invalid as first:
        answer = ask(f"{system} {prompts.RETRY[first.rule]}", points)
        try:
            turns = check.parse(answer, length)
        except check.Invalid as second:
            again = "twice" if second.rule == first.rule else "on the second try"
            raise Failure(f"the model's script {PHRASES[second.rule]} {again}") from None
    tick(total, total)
    return turns
