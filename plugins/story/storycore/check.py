"""The inputs of the write command: checked before any work is done."""

import os
import time

from dock_plugin import files
from dock_plugin.cancel import Failure

LENGTHS = {"short": (300, 150, 600), "medium": (800, 400, 1500), "long": (1500, 800, 3000)}  # target, min, max words
AUDIENCES = {
    "kids": "The readers are young children. Keep the story gentle and age-appropriate, with a warm tone "
            "and a happy ending: no violence, no gore, no sexual content, nothing frightening.",
    "adult": "The readers are adults. Mature themes are allowed, but no explicit sexual content.",
}


def check(inputs, cwd):
    """Returns (audience, length, output path) or raises Failure (told to the user, exit_code 1)."""
    audience = inputs.get("audience") or "kids"
    if audience not in AUDIENCES:
        raise Failure(f"audience must be one of {', '.join(AUDIENCES)}")
    length = inputs.get("length") or "short"
    if length not in LENGTHS:
        raise Failure(f"length must be one of {', '.join(LENGTHS)}")
    name = inputs.get("output") or time.strftime("story-%Y%m%d-%H%M%S.md")
    files.plain_name(name, "output", 240)
    if ".." in name:
        raise Failure("output must be a file name in the current folder")
    if not name.endswith(".md"):
        raise Failure("output must end with .md")
    path = os.path.join(cwd, name)
    files.Outputs.check([path])
    return audience, length, path


def system_prompt(audience, length):
    target = LENGTHS[length][0]
    return (f"You are a storyteller. Write one complete story of about {target} words, in plain paragraphs "
            f"separated by blank lines, with no headings or commentary. {AUDIENCES[audience]} "
            "Start with a first line of the form `TITLE: <title>`, then a blank line, then the story.")
