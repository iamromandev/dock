"""Checks the model's answer against the sentences and builds the version-1 scene document. The narration always
comes from the original sentences, never from the model."""

import math
import re
import unicodedata

MAX_TEXT = 300
MIN_SCENES = 3
MAX_SCENES = 20
WORDS_PER_SECOND = 2.5
DROPPED = frozenset({"Cf", "Zl", "Zp", "Cs", "Co"})


class Invalid(Exception):
    """The model's answer does not match the schema or the coverage rule."""


def clean(text) -> str:
    """One printable line: format, line/paragraph separator, surrogate and private-use characters (bidi marks, zero-width) are dropped, control characters become spaces."""
    text = "".join(c for c in str(text) if unicodedata.category(c) not in DROPPED)
    return re.sub(r"[\x00-\x1f\x7f-\x9f]+", " ", text).strip()


def text_of(value, what) -> str:
    if not isinstance(value, str):
        raise Invalid(f"{what} must be a string")
    cleaned = clean(value)
    if not cleaned or len(cleaned) > MAX_TEXT:
        raise Invalid(f"{what} must be 1-{MAX_TEXT} characters")
    return cleaned


def whole(value, what) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise Invalid(f"{what} must be a whole number")
    return value


def validate(a, n: int, count: int | None) -> None:
    """Raises Invalid unless the answer has the schema and `count` scenes (or 3-20, or n when n < 3, when count is
    None) whose ends move forward through sentences 1..n. Rewrites each scene's first/last (1-based) so the scenes
    cover every sentence once, in order."""
    if not isinstance(a, dict):
        raise Invalid("the answer must be an object")
    text_of(a.get("style"), "style")
    chars = a.get("characters")
    scenes = a.get("scenes")
    if not isinstance(chars, list) or not isinstance(scenes, list):
        raise Invalid("characters and scenes must be lists")
    names = set()
    for c in chars:
        if not isinstance(c, dict):
            raise Invalid("a character must be an object")
        name = text_of(c.get("name"), "character name")
        text_of(c.get("description"), "character description")
        if name in names:
            raise Invalid(f"character {name} is listed twice")
        names.add(name)
    if count is not None:
        wanted = count == len(scenes)
    else:
        wanted = len(scenes) == n if n < MIN_SCENES else MIN_SCENES <= len(scenes) <= MAX_SCENES
    if not wanted:
        raise Invalid(f"wrong number of scenes: {len(scenes)}")
    # Only the scene ends count: a small model often slips a number (skips a sentence, overlaps by one, stops one
    # short), so each scene starts right after the previous end and the last scene ends at sentence n. Ends that
    # do not move forward are refused.
    previous = 0
    for i, s in enumerate(scenes):
        if not isinstance(s, dict):
            raise Invalid("a scene must be an object")
        whole(s.get("first"), "first")
        last = n if i == len(scenes) - 1 else whole(s.get("last"), "last")
        whole(s.get("last"), "last")
        if last <= previous:
            raise Invalid(f"scene {i + 1} ends at sentence {last}, not after sentence {previous}")
        s["first"], s["last"] = previous + 1, last
        previous = last
        text_of(s.get("description"), "scene description")
        in_scene = s.get("characters")
        if not isinstance(in_scene, list):
            raise Invalid("a scene's characters must be a list")
        for name in in_scene:
            if text_of(name, "scene character") not in names:
                raise Invalid(f"scene character {clean(name)} is not listed")


def seconds(narration: str) -> int:
    return max(2, math.ceil(len(narration.split()) / WORDS_PER_SECOND))


def prompt(style: str, chars: list[dict], scene: dict) -> str:
    """The style, the description of each character in the scene (in the scene's order) and the scene's description."""
    by_name = {c["name"]: c["description"] for c in chars}
    in_scene = [f"{name}: {by_name[name]}" for name in scene["characters"]]
    return "; ".join([style, *in_scene, scene["description"]])


def build(a: dict, sentences: list[str], source: str) -> dict:
    """The version-1 document from a validated answer."""
    style = clean(a["style"])
    chars = [{"name": clean(c["name"]), "description": clean(c["description"])} for c in a["characters"]]
    out = []
    for number, s in enumerate(a["scenes"], 1):
        narration = "".join(sentences[s["first"] - 1 : s["last"]]).strip()
        in_scene = list(dict.fromkeys(clean(c) for c in s["characters"]))
        scene = {"characters": in_scene, "description": clean(s["description"])}
        out.append({
            "number": number,
            "narration": narration,
            **scene,
            "image_prompt": prompt(style, chars, scene),
            "seconds": seconds(narration),
        })
    return {"version": 1, "source": clean(source), "style": style, "characters": chars, "scenes": out}
