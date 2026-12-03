"""The inputs of the music command: checked before any request is made."""

import os
import re

from plugkit import files
from plugkit.cancel import Failure

MAX_SECONDS = 90
DEFAULT_SECONDS = 30
MAX_PROMPT = 500


def int_in(inputs, key, low, high, default):
    value = inputs.get(key)
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise Failure(f"{key} must be an integer from {low} to {high}")
    return value


def stem_of(prompt):
    """A short file name stem from the prompt: lower-case words joined by dashes."""
    stem = re.sub(r"[^a-z0-9]+", "-", prompt.lower()).strip("-")[:40].strip("-")
    return stem or "music"


def check(inputs):
    """Returns (prompt, seconds, seed or None, output name or None) or raises Failure."""
    prompt = inputs.get("prompt")
    if not isinstance(prompt, str):
        raise Failure("music needs the input prompt", -32602)
    prompt = "".join(c for c in prompt if c.isprintable() or c in "\n\t").strip()
    if not prompt or len(prompt) > MAX_PROMPT:
        raise Failure(f"prompt must be from 1 to {MAX_PROMPT} characters")
    seconds = int_in(inputs, "seconds", 1, MAX_SECONDS, DEFAULT_SECONDS)
    seed = int_in(inputs, "seed", 0, 2**32 - 1, None)
    name = inputs.get("output")
    if name is not None:
        if not isinstance(name, str) or not name:
            raise Failure("output must be a file name in the current folder")
        files.plain_name(name, "output", 240)
        if not name.endswith(".wav") or name == ".wav":
            raise Failure("output must be a name ending with .wav")
    return prompt, seconds, seed, name


def free_path(cwd, stem):
    """The first of stem.wav, stem-2.wav, ... that does not exist in cwd."""
    n = 1
    while True:
        path = os.path.join(cwd, f"{stem}.wav" if n == 1 else f"{stem}-{n}.wav")
        if not os.path.lexists(path):
            return path
        n += 1
