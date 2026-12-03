"""scenes.load.load: the scene file's checks (R2) and the cleaning of its text."""

import json

import pytest

from plugkit.cancel import Failure
from scenes.load import load


def doc(**kw):
    base = {"version": 1, "source": "fox.md", "scenes": [{"narration": "Hello there.", "image_prompt": "a fox"}]}
    base.update(kw)
    return json.dumps(base).encode()


def scenes(n, **kw):
    return [{"narration": f"Line {i}.", "image_prompt": f"pic {i}", **kw} for i in range(n)]


def test_valid_file_gives_story_with_cleaned_text():
    # catches: text from the file reaching later stages with control or bidi characters
    raw = doc(source="fo\x1bx‮.md", scenes=[{"narration": "A\r\nB\x07​C", "image_prompt": "a\nfox\x1b"}])
    story = load(raw)
    assert story.source == "fo x.md"
    assert story.scenes[0].narration == "A\nB C"
    assert story.scenes[0].image_prompt == "a fox"


def test_single_scene_and_twenty_scenes_are_valid():
    # catches: an off-by-one at either end of the 1-20 range
    assert len(load(doc(scenes=scenes(1))).scenes) == 1
    assert len(load(doc(scenes=scenes(20))).scenes) == 20


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        (b"not json", "not valid JSON"),
        (b"[]", "must be a JSON object"),
        (doc(version=2), "version 1"),
        (doc(scenes=[]), "1-20 scenes"),
        (doc(scenes=scenes(21)), "1-20 scenes"),
        (doc(scenes="x"), "1-20 scenes"),
        (doc(scenes=[{"narration": "ok", "image_prompt": "p"}, "x"]), "scene 2: must be an object"),
        (doc(scenes=[{"narration": "", "image_prompt": "p"}]), "scene 1: narration must be a non-empty string"),
        (doc(scenes=[{"narration": " \x07 ", "image_prompt": "p"}]), "scene 1: narration must be a non-empty string"),
        (doc(scenes=[{"narration": "ok", "image_prompt": 5}]), "scene 1: image_prompt must be a non-empty string"),
        (doc(scenes=[{"narration": "ok"}]), "scene 1: image_prompt must be a non-empty string"),
        (doc(scenes=[*scenes(2), {"narration": "x" * 20_001, "image_prompt": "p"}]), "scene 3: narration is longer than 20000"),
        (doc(scenes=[{"narration": "ok", "image_prompt": "p" * 2001}]), "scene 1: image_prompt is longer than 2000"),
    ],
)
def test_bad_files_are_refused_with_a_message_naming_the_problem(raw, message):
    # catches: a missing check, or a message without the scene number and field
    with pytest.raises(Failure, match=message):
        load(raw)


def test_limits_are_inclusive():
    # catches: rejecting exactly 20000 / 2000 characters
    story = load(doc(scenes=[{"narration": "x" * 20_000, "image_prompt": "p" * 2000}]))
    assert len(story.scenes[0].narration) == 20_000
