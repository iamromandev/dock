"""script.write with recorded model answers: points, merge, dialogue, one retry."""

import pytest

from plugkit.cancel import Failure
from script import check, prompts, write
from test_check import GOOD, lines


class Model:
    """ask(system, text): answer n is `answers[n-1]`; every call is recorded."""

    def __init__(self, *answers):
        self.answers, self.calls = list(answers), []

    def __call__(self, system, text):
        self.calls.append((system, text))
        return self.answers[len(self.calls) - 1]


def run(model, text="the source", length="short"):
    ticks = []
    turns = write.write_script(text, length, model, lambda done, total: ticks.append((done, total)))
    return turns, ticks


def test_good_path_asks_for_points_then_for_the_dialogue():
    # catches: the dialogue written from the source instead of the points, or a missing stage
    model = Model("- one\n- two", GOOD)
    turns, ticks = run(model)
    assert turns == check.parse(GOOD)
    assert [c[0] for c in model.calls] == [prompts.POINTS, prompts.dialogue("short")]
    assert model.calls[0][1] == "the source" and model.calls[1][1] == "- one\n- two"
    assert ticks[-1] == (2, 2)
    assert "24" in prompts.dialogue("short") and "A:" in prompts.dialogue("short")


def test_several_chunks_get_one_points_call_each_then_a_merge():
    # catches: chunks dropped, or no merge call for several chunks
    text = ("word " * 13000).strip()  # four chunks
    model = Model("p1", "p2", "p3", "p4", "merged", GOOD)
    run(model, text)
    assert [c[0] for c in model.calls] == [prompts.POINTS] * 4 + [prompts.MERGE, prompts.dialogue("short")]
    assert model.calls[4][1] == "p1\n\np2\n\np3\n\np4" and model.calls[5][1] == "merged"


def test_a_bad_dialogue_is_retried_once_with_the_rule_that_failed():
    # catches: no retry, or a retry that does not say what was wrong
    model = Model("- a", lines(10, 20), GOOD)
    turns, _ = run(model)
    assert turns == check.parse(GOOD)
    assert len(model.calls) == 3
    assert model.calls[2][0].startswith(prompts.dialogue("short")) and prompts.RETRY["too short"] in model.calls[2][0]


def test_two_bad_dialogues_fail_naming_the_rule_and_ask_no_third_time():
    # catches: a third call, or a failure that does not name the rule
    model = Model("- a", lines(10, 20), lines(10, 20))
    with pytest.raises(Failure, match="too short twice"):
        run(model)
    assert len(model.calls) == 3


@pytest.mark.parametrize("rule", ["format", "one host", "balance", "turn too long", "too short", "too long"])
def test_every_rule_has_a_retry_hint_and_a_failure_wording(rule):
    # catches: a rule that raises KeyError instead of retrying or failing in words
    assert rule in prompts.RETRY and rule in write.PHRASES


class Echo:
    """A model that answers every points call with `big` characters, every merge with `big` and the dialogue with GOOD."""

    def __init__(self, big=6000):
        self.big, self.calls = big, []

    def __call__(self, system, text):
        self.calls.append((system, text))
        if system == prompts.POINTS:
            return "p" * self.big
        if system == prompts.MERGE:
            return "m" * self.big
        return GOOD


def test_many_chunks_are_merged_in_rounds_that_each_fit_one_call():
    # catches: one merge call over every answer (over the model's context), or a group that does not fit
    from text.source import chunk, fits

    model = Echo()
    text = ("word " * 70000).strip()
    turns, ticks = run(model, text)
    merges = [text for system, text in model.calls if system == prompts.MERGE]
    assert [c[0] for c in model.calls].count(prompts.POINTS) == len(chunk(text))
    assert len(merges) > len(chunk(text)) // 3 and all(fits(t) for t in merges)
    assert any(t.startswith("m") for t in merges)  # a later round merged earlier merges
    assert model.calls[-1][0] == prompts.dialogue("short") and model.calls[-1][1] == "m" * 6000
    assert turns == check.parse(GOOD) and all(done <= total for done, total in ticks)


def test_a_source_over_the_chunk_cap_is_refused_before_any_model_call():
    # catches: a huge source starting dozens of calls before failing
    model = Model()
    with pytest.raises(Failure, match=str(write.MAX_CHUNKS)):
        run(model, "x" * 20000 * (write.MAX_CHUNKS + 1))
    assert model.calls == []


def test_the_chunk_cap_itself_is_accepted_and_merges_in_rounds_within_the_round_cap():
    # catches: a cap the rounds cannot handle even with large answers (1250 tokens each)
    model = Echo(big=5000)
    run(model, "x" * 20000 * write.MAX_CHUNKS)
    assert sum(system == prompts.POINTS for system, _ in model.calls) == write.MAX_CHUNKS


def test_empty_key_points_fail_before_the_dialogue_call():
    # catches: a dialogue written from nothing
    model = Model(" \n", GOOD)
    with pytest.raises(Failure, match="found nothing to talk about"):
        run(model)
    assert len(model.calls) == 1
