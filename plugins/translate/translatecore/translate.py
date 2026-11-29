"""Translating: a plain text in chunks, subtitle cues in numbered batches the model must answer in full."""

from dock_plugin.cancel import Failure

from . import markdown, prompts, subs
from .text import chunk, fits


def translate_text(text, to, source, ask, tick):
    """The translation of `text` (cut into chunks that each fit one call, joined by a blank line) and the number of
    chunks. `ask(system, text)` returns the model's answer; `tick(done, total)` reports progress."""
    parts = chunk(text)
    system = prompts.system(to, source)
    out = []
    tick(0, len(parts))
    for part in parts:
        answer = ask(system, part).strip()
        if not answer:
            raise Failure("Ollama sent an empty answer")
        out.append(answer)
        tick(len(out), len(parts))
    return "\n\n".join(out), len(parts)


def translate_markdown(text, to, source, ask, tick):
    """Like translate_text for Markdown: code, URLs, tags and front matter are hidden behind placeholders, which must
    come back once each (one new try, then an error naming the chunk). Leading indentation, the separators between
    chunks, the whitespace at both ends and the line endings are the file's own."""
    masked, spans = markdown.mask(text)
    head, parts, seps, tail = markdown.cut(masked)
    eol = markdown.line_ending(text)
    if sorted(int(n) for p in parts for n in markdown.PLACEHOLDER.findall(p)) != list(range(len(spans))):
        raise Failure("the text could not be cut into parts without splitting a placeholder")
    system = prompts.system(to, source, "markdown")
    out = []
    tick(0, len(parts))
    for number, part in enumerate(parts, 1):
        expected = [int(n) for n in markdown.PLACEHOLDER.findall(part)]
        indent = part[:len(part) - len(part.lstrip())]
        for attempt in (1, 2):
            answer = ask(system, part).strip()
            if not answer:
                raise Failure("Ollama sent an empty answer")
            try:
                out.append(markdown.unmask(indent + answer, spans, expected, eol))
                break
            except subs.Mismatch:
                if attempt == 2:
                    raise Failure(f"the model's answer did not match chunk {number} of {len(parts)}; "
                                  "nothing was written") from None
        tick(number, len(parts))
    glue = [s.replace("\n", eol) for s in seps] + [""]
    return head.replace("\n", eol) + "".join(a + b for a, b in zip(out, glue, strict=True)) + tail.replace("\n", eol), len(parts)


def batches(numbered):
    """The numbered cues cut into runs of at most 40 cues whose text fits one call. Raises Failure for a cue too long."""
    batch = []
    for item in numbered:
        if batch and (len(batch) == subs.BATCH or not fits(subs.format_batch([*batch, item]))):
            yield batch
            batch = []
        if not batch and not fits(subs.format_batch([item])):
            raise Failure(f"cue {item[0]} is too long to translate")
        batch.append(item)
    if batch:
        yield batch


def translate_cues(doc, to, source, ask, tick):
    """Replaces the text lines of every cue of `doc` with their translation, 40 cues per call; returns the number of
    cues translated. A reply that does not hold exactly the cues sent is asked for once more, then it is an error."""
    numbered = [(n, c) for n, c in enumerate((i for i in doc.items if isinstance(i, subs.Cue)), 1) if c.sendable]
    system = prompts.system(to, source, "cues")
    tick(0, len(numbered))
    done = 0
    for batch in batches(numbered):
        numbers = [n for n, _ in batch]
        wire = subs.format_batch(batch)
        for attempt in (1, 2):
            try:
                found = subs.parse_batch(ask(system, wire), numbers)
                break
            except subs.Mismatch:
                if attempt == 2:
                    raise Failure(f"the model's answer did not match cues {numbers[0]}\u2013{numbers[-1]}; "
                                  "nothing was written") from None
        for n, cue in batch:
            cue.lines = found[n]
        done += len(batch)
        tick(done, len(numbered))
    return len(numbered)
