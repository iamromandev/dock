"""Asks the model to group numbered sentences into scenes. The model never copies the story text."""

import json

from plugkit import llm
from plugkit.cancel import Failure

from .build import MAX_SCENES, MIN_SCENES, Invalid, validate

NUM_CTX = 16384

SCHEMA = {
    "type": "object",
    "required": ["style", "characters", "scenes"],
    "properties": {
        "style": {"type": "string"},
        "characters": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["name", "description"],
                "properties": {"name": {"type": "string"}, "description": {"type": "string"}},
            },
        },
        "scenes": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["first", "last", "characters", "description"],
                "properties": {
                    "first": {"type": "integer"},
                    "last": {"type": "integer"},
                    "characters": {"type": "array", "items": {"type": "string"}},
                    "description": {"type": "string"},
                },
            },
        },
    },
}

SYSTEM = (
    "You turn a story into scenes for a picture video. The story arrives as numbered sentences (S1, S2, ...). "
    "Group consecutive sentences into scenes: each scene has the number of its first and last sentence, the first "
    "scene starts at 1, each scene starts right after the previous one ends, and the last scene ends at the last "
    "sentence, so no sentence is skipped or used twice. Do not write or copy any story text. "
    "Set one art style for the whole video as a short phrase. Describe each character once, in a short visual "
    "description (looks, clothes, colours) that stays the same in every scene. For each scene give the names of the "
    "characters that appear in it (only names from your character list) and a short description of what the "
    "scene shows. A story with no characters has an empty character list. Answer with JSON only."
)


def instruction(count: int | None, n: int) -> str:
    if count is None and n >= MIN_SCENES:
        return f"Now choose {MIN_SCENES}-{MAX_SCENES} scenes."
    exact = count if count is not None else n
    return f"Now use exactly {exact} scene{'' if exact == 1 else 's'}."


def ask(ctx, numbered: str, count: int | None, n: int) -> dict:
    """The model's scenes for `n` numbered sentences, checked by build.validate. A bad answer (not JSON, wrong
    schema or ranges) is asked for once more; a second bad answer raises Failure."""
    text = f"{numbered}\n\n{instruction(count, n)}"
    for _ in range(2):
        answer = llm.chat(ctx, SYSTEM, text, num_ctx=NUM_CTX, format=SCHEMA)
        try:
            content = answer.get("content") if isinstance(answer, dict) else None
            if not isinstance(content, str):
                continue
            parsed = json.loads(content)
            validate(parsed, n, count)
            return parsed
        except (ValueError, RecursionError, Invalid):  # json.JSONDecodeError is a ValueError
            continue
    raise Failure("the model did not return usable scenes")
