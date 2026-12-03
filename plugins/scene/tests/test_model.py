"""scenes.model.ask: one call through llm.chat, one retry, then a clear failure (R9, AC5)."""

import pytest

from plugkit.cancel import Failure
from scenes import model

GOOD = {
    "style": "watercolor",
    "characters": [{"name": "Fen", "description": "red fox"}],
    "scenes": [{"first": 1, "last": 3, "characters": ["Fen"], "description": "a den"}],
}
NUMBERED = "S1: One.\nS2: Two.\nS3: Three."


def test_bad_then_good_asks_twice_and_returns_the_good_answer(fake):  # bug: no retry after invalid JSON
    ctx = fake(["not json", GOOD])
    assert model.ask(ctx, NUMBERED, 1, 3) == GOOD
    assert len(ctx.requests) == 2


def test_wrong_coverage_counts_as_bad(fake):  # bug: the retry only covers bad JSON, not bad ranges
    disorder = {**GOOD, "scenes": [{"first": 1, "last": 2, "characters": [], "description": "x"},
                                   {"first": 1, "last": 1, "characters": [], "description": "y"}]}
    ctx = fake([disorder, GOOD])
    assert model.ask(ctx, NUMBERED, 1, 3) == GOOD


def test_bad_twice_fails_with_the_message_after_exactly_two_calls(fake):  # bug: a third call, or a different error
    ctx = fake(["[1]", "{"])
    with pytest.raises(Failure, match="the model did not return usable scenes"):
        model.ask(ctx, NUMBERED, 1, 3)
    assert len(ctx.requests) == 2


def test_request_carries_schema_context_and_the_scene_count(fake):  # bug: no format, so free text comes back
    ctx = fake([GOOD])
    model.ask(ctx, NUMBERED, 1, 3)
    req = ctx.requests[0]
    assert req["format"] == model.SCHEMA
    assert req["num_ctx"] == 16384
    assert req["system"] == model.SYSTEM
    assert req["text"].startswith(NUMBERED)
    assert "exactly 1 scene" in req["text"]


def test_without_a_count_the_model_is_told_the_range(fake):  # bug: the prompt demands a fixed count when none was given
    three = {**GOOD, "scenes": [{"first": i, "last": i, "characters": [], "description": "x"} for i in (1, 2, 3)]}
    ctx = fake([three])
    model.ask(ctx, NUMBERED, None, 3)
    assert "choose 3-20 scenes" in ctx.requests[0]["text"]


def test_missing_content_counts_as_bad(fake):  # bug: None content raises TypeError -> internal error
    ctx = fake([None, GOOD])
    assert model.ask(ctx, NUMBERED, 1, 3) == GOOD
    with pytest.raises(Failure, match="did not return usable scenes"):
        model.ask(fake([None]), NUMBERED, 1, 3)
