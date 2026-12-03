"""Reads and checks the version-1 scene file made by the scene plugin. Only the source name and each scene's
narration and image prompt are used."""

import json
import re
import unicodedata
from dataclasses import dataclass

from plugkit.cancel import Failure

MIN_SCENES = 1
MAX_SCENES = 20
MAX_NARRATION = 20_000
MAX_PROMPT = 2_000
DROPPED = frozenset({"Cf", "Zl", "Zp", "Cs", "Co"})


@dataclass(frozen=True)
class Scene:
    narration: str
    image_prompt: str


@dataclass(frozen=True)
class Story:
    source: str | None
    scenes: list[Scene]


def clean(text) -> str:
    """One printable line: format, line/paragraph separator, surrogate and private-use characters (bidi marks,
    zero-width) are dropped, control characters become spaces."""
    text = "".join(c for c in str(text) if unicodedata.category(c) not in DROPPED)
    return re.sub(r"[\x00-\x1f\x7f-\x9f]+", " ", text).strip()


def clean_lines(text: str) -> str:
    """Like clean, but line breaks stay (as \\n) and each line is cleaned on its own."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return "\n".join(clean(line) for line in text.split("\n")).strip("\n")


def text_of(value, number: int, field: str, limit: int, keep_lines: bool) -> str:
    cleaned = clean_lines(value) if isinstance(value, str) and keep_lines else clean(value) if isinstance(value, str) else ""
    if not cleaned:
        raise Failure(f"scene {number}: {field} must be a non-empty string")
    if len(cleaned) > limit:
        raise Failure(f"scene {number}: {field} is longer than {limit} characters")
    return cleaned


def load(raw: bytes) -> Story:
    """The checked story. Raises Failure naming the scene and the field that is wrong."""
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        raise Failure("the scene file is not valid JSON") from None
    if not isinstance(data, dict):
        raise Failure("the scene file must be a JSON object")
    if data.get("version") != 1 or isinstance(data.get("version"), bool):
        raise Failure("the scene file must be version 1 (made by the scene plugin)")
    items = data.get("scenes")
    if not isinstance(items, list) or not MIN_SCENES <= len(items) <= MAX_SCENES:
        count = len(items) if isinstance(items, list) else "not a list"
        raise Failure(f"the scene file must have {MIN_SCENES}-{MAX_SCENES} scenes (it has {count})")
    scenes = []
    for number, item in enumerate(items, 1):
        if not isinstance(item, dict):
            raise Failure(f"scene {number}: must be an object")
        scenes.append(Scene(
            text_of(item.get("narration"), number, "narration", MAX_NARRATION, True),
            text_of(item.get("image_prompt"), number, "image_prompt", MAX_PROMPT, False),
        ))
    source = data.get("source")
    return Story(clean(source) if isinstance(source, str) and clean(source) else None, scenes)
