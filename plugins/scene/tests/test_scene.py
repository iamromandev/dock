"""The scene command against a real temporary folder and a fake model (AC1, AC2, AC6, AC7, AC8)."""

import json
import os
import threading
import time

import pytest

from commands.run import run
from plugkit import cancel
from plugkit.cancel import Cancelled, Failure
from text import story

STORY = "# Fox\n\nFen lived by the wood. Every night he hid. Owl came by. They talked a lot. Dawn broke. Fen smiled.\n"


def sentence_count(md):
    return len(story.sentences(story.plain(md)))


def model_answer(n, k, extra=None):
    """A good answer that splits n sentences into k scenes."""
    cuts = [round(i * n / k) for i in range(k + 1)]
    scenes = [
        {"first": cuts[i] + 1, "last": cuts[i + 1], "characters": ["Fen"], "description": f"scene {i + 1}"}
        for i in range(k)
    ]
    return {
        "style": "watercolor",
        "characters": [{"name": "Fen", "description": "red fox"}],
        "scenes": scenes,
        **(extra or {}),
    }


@pytest.fixture
def folder(tmp_path):
    (tmp_path / "fox.md").write_text(STORY)
    return tmp_path


def invoke(fake, folder, script, **inputs):
    ctx = fake(script, cwd=str(folder), in_dir=str(folder))
    inputs.setdefault("file", "fox.md")
    return run(inputs, ctx), ctx


def written(folder):
    return sorted(p.name for p in folder.iterdir() if p.name != "fox.md")


def test_default_run_writes_a_checked_scene_file(fake, folder, capsys):  # bug: AC1 path or count wrong
    result, ctx = invoke(fake, folder, [model_answer(6, 3)])
    path = folder / "fox.scenes.json"
    doc = json.loads(path.read_text())
    assert result == {"file": str(path), "scenes": 3}
    assert doc["source"] == "fox.md" and len(doc["scenes"]) == 3
    assert "saved fox.scenes.json (3 scenes)" in capsys.readouterr().out
    plain_text = story.plain(STORY)
    assert " ".join(s["narration"] for s in doc["scenes"]).split() == plain_text.split()  # R6
    assert all(doc["style"] in s["image_prompt"] and "Fen: red fox" in s["image_prompt"] for s in doc["scenes"])
    assert written(folder) == ["fox.scenes.json"]


def test_scenes_option_gives_exactly_that_many(fake, folder):  # bug: the count is ignored
    result, ctx = invoke(fake, folder, [model_answer(6, 4)], scenes=4)
    assert result["scenes"] == 4
    assert "exactly 4 scenes" in ctx.requests[0]["text"]


@pytest.mark.parametrize("bad", [0, 21, "x", True, -1])
def test_bad_scenes_values_are_refused_before_the_model(fake, folder, bad):  # bug: 0 or 21 reach the model
    ctx = fake([model_answer(6, 3)], cwd=str(folder), in_dir=str(folder))
    with pytest.raises(Failure):
        run({"file": "fox.md", "scenes": bad}, ctx)
    assert ctx.requests == [] and written(folder) == []


def test_more_scenes_than_sentences_is_refused(fake, folder):  # bug: count > sentences accepted
    (folder / "two.md").write_text("One. Two.")
    ctx = fake([model_answer(2, 2)], cwd=str(folder), in_dir=str(folder))
    with pytest.raises(Failure, match="sentences"):
        run({"file": "two.md", "scenes": 5}, ctx)
    assert ctx.requests == []


def test_a_story_with_two_sentences_gets_two_scenes_automatically(fake, folder):  # bug: auto count needs >= 3
    (folder / "two.md").write_text("One. Two.")
    result, _ = invoke(fake, folder, [model_answer(2, 2)], file="two.md")
    assert result["scenes"] == 2


def test_model_cannot_change_the_narration(fake, folder):  # bug: model text leaks into the narration (NFR1)
    answer = model_answer(6, 3)
    for s in answer["scenes"]:
        s["narration"] = "REWORDED"
    invoke(fake, folder, [answer])
    doc = json.loads((folder / "fox.scenes.json").read_text())
    assert all("REWORDED" not in s["narration"] for s in doc["scenes"])


def test_two_bad_answers_fail_and_write_nothing(fake, folder):  # bug: partial file after a failed run (AC3, AC5)
    disorder = model_answer(6, 3)
    disorder["scenes"][0], disorder["scenes"][1] = disorder["scenes"][1], disorder["scenes"][0]
    ctx = fake([disorder], cwd=str(folder), in_dir=str(folder))
    with pytest.raises(Failure, match="did not return usable scenes"):
        run({"file": "fox.md"}, ctx)
    assert len(ctx.requests) == 2 and written(folder) == []


def test_control_characters_from_the_model_are_cleaned(fake, folder):  # bug: escape codes reach the file (NFR2)
    answer = model_answer(6, 3)
    answer["scenes"][0]["description"] = "a\x1b[2Jden‮"
    invoke(fake, folder, [answer])
    assert json.loads((folder / "fox.scenes.json").read_text())["scenes"][0]["description"] == "a [2Jden"


def make_empty(folder):
    (folder / "bad.md").write_text("")


def make_markup_only(folder):
    (folder / "bad.md").write_text("---\na: b\n---\n# \n")


def make_not_utf8(folder):
    (folder / "bad.md").write_bytes(b"Fen \xff\xfe hid.")


def make_too_big(folder):
    (folder / "bad.md").write_text("Fen hid. " * 20)


def make_too_many_chars(folder):
    (folder / "bad.md").write_text("Fen hid. " * 3400)  # 30,600 characters


def make_link_inside(folder):
    os.symlink(folder / "fox.md", folder / "bad.md")


def make_link_outside(folder):
    outside = folder.parent / (folder.name + "-outside.md")
    outside.write_text(STORY)
    os.symlink(outside, folder / "bad.md")


def make_pdf(folder):
    (folder / "bad.pdf").write_text(STORY)


@pytest.mark.parametrize(
    "make",
    [make_empty, make_markup_only, make_not_utf8, make_too_big, make_too_many_chars, make_link_inside,
     make_link_outside, make_pdf],
)
def test_unusable_inputs_are_refused_and_nothing_is_written(fake, folder, monkeypatch, make):  # bug: AC6 gap
    monkeypatch.setenv("DOCK_SCENE_MAX_BYTES", "100" if make is make_too_big else "65536")
    make(folder)
    name = "bad.pdf" if make is make_pdf else "bad.md"
    ctx = fake([model_answer(6, 3)], cwd=str(folder), in_dir=str(folder))
    with pytest.raises(Failure):
        run({"file": name}, ctx)
    assert ctx.requests == []
    assert not [p for p in folder.iterdir() if "scenes" in p.name or p.name.startswith(".")]


def test_existing_output_is_refused_and_unchanged(fake, folder):  # bug: overwrite of an existing file (AC7)
    (folder / "fox.scenes.json").write_text("mine")
    ctx = fake([model_answer(6, 3)], cwd=str(folder), in_dir=str(folder))
    with pytest.raises(Failure, match="already exists"):
        run({"file": "fox.md"}, ctx)
    assert (folder / "fox.scenes.json").read_text() == "mine" and ctx.requests == []


def test_output_option_names_the_file_and_adds_json(fake, folder):  # bug: -o ignored or extension missing
    invoke(fake, folder, [model_answer(6, 3)], output="short")
    assert written(folder) == ["short.json"]
    with pytest.raises(Failure):
        invoke(fake, folder, [model_answer(6, 3)], output="../escape.json")


def test_a_30k_character_story_is_processed_quickly(fake, folder):  # bug: quadratic splitting or building (NFR3)
    text = "Fen hid in the dark wood. " * 1150  # about 29,900 characters
    (folder / "big.md").write_text(text)
    n = sentence_count(text)
    ctx = fake([model_answer(n, 20)], cwd=str(folder), in_dir=str(folder))
    start = time.monotonic()
    run({"file": "big.md"}, ctx)
    assert time.monotonic() - start < 1.0  # the fake model answers at once


def test_a_cancel_during_the_model_call_ends_quickly_and_leaves_no_file(fake, folder, blocker):  # bug: NFR4
    ctx = fake([blocker], cwd=str(folder), in_dir=str(folder))
    threading.Timer(0.2, cancel.cancelled.set).start()
    start = time.monotonic()
    with pytest.raises(Cancelled):
        run({"file": "fox.md"}, ctx)
    assert time.monotonic() - start < 1.0
    assert written(folder) == []


def test_control_characters_in_the_file_name_stay_out_of_the_output(fake, folder, capsys):  # bug: escape in name
    (folder / "a\x1b[2J.md").write_text(STORY)
    result, _ = invoke(fake, folder, [model_answer(6, 3)], file="a\x1b[2J.md")
    out = capsys.readouterr().out
    assert os.path.basename(result["file"]) == "story.scenes.json"
    assert "\x1b" not in out and "\x1b" not in result["file"]


def test_too_long_raw_text_is_refused_before_markup_work(fake, folder):  # bug: plain() runs on huge input
    (folder / "big.md").write_text("[" * 40000)
    ctx = fake([model_answer(6, 3)], cwd=str(folder), in_dir=str(folder))
    start = time.monotonic()
    with pytest.raises(Failure, match="characters"):
        run({"file": "big.md"}, ctx)
    assert time.monotonic() - start < 1.0 and ctx.requests == []


def test_cancel_during_text_preparation_ends_quickly(fake, folder, monkeypatch):  # bug: plain() not cancellable
    (folder / "slow.md").write_text(STORY)
    monkeypatch.setattr("commands.run.plain", lambda t: time.sleep(5) or t)
    ctx = fake([model_answer(6, 3)], cwd=str(folder), in_dir=str(folder))
    threading.Timer(0.2, cancel.cancelled.set).start()
    start = time.monotonic()
    with pytest.raises(Cancelled):
        run({"file": "slow.md"}, ctx)
    assert time.monotonic() - start < 1.5
