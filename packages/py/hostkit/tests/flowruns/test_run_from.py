"""flow.run starting part way: reused steps, the step_done callback, and the TOML round trip a record relies on."""

import tomllib

import pytest
from hostkit import flow
from hostkit.flow import Flow, Step

THREE = Flow(
    {"topic": {"type": "string", "required": True}},
    (
        Step("p.a", "one", {"topic": "{params.topic}"}),
        Step("p.b", "two", {"file": "{steps.1.file}"}, label="mid"),
        Step("p.c", "three", {"file": "{steps.2.file}", "dir": "{work}"}),
    ),
)


class Calls:
    """A StepRunner that records what it was asked and answers from a table (or fails a step)."""

    def __init__(self, answers=None, fail=None):
        self.calls = []
        self.answers = answers or {}
        self.fail = fail

    def __call__(self, plugin, command, inputs):
        self.calls.append((plugin, command, inputs))
        if command == self.fail:
            return {"exit_code": 1}
        return {"exit_code": 0, "outputs": self.answers.get(command, {})}


def test_reused_steps_are_not_invoked_and_feed_later_steps(tmp_path):
    # bug: a reused step is run again, or its outputs do not reach {steps.N.x}
    lines = []
    runner = Calls({"three": {"ok": 1}})
    earlier = [{"file": "/o/1"}, {"file": "/o/2"}]
    result = flow.run(THREE, {"topic": "t"}, runner, tmp_path, lines.append, first=3, earlier=earlier)
    assert runner.calls == [("p.c", "three", {"file": "/o/2", "dir": str(tmp_path)})]
    assert lines == ["[1/3] reused p.a one", "[2/3] reused p.b two (mid)", "[3/3] p.c three"]
    assert result.ok and result.done == 3
    assert result.outputs == [*earlier, {"ok": 1}]


def test_step_done_is_called_for_each_finished_step_only():
    # bug: the callback fires for a failed or a reused step, or not before the next step starts
    seen = []
    runner = Calls({"one": {"file": "a"}, "two": {"file": "b"}}, fail="three")

    def done(n, outputs):
        seen.append((n, outputs, len(runner.calls)))

    result = flow.run(THREE, {"topic": "t"}, runner, "/w", lambda _l: None, step_done=done)
    assert not result.ok and result.failed_step == 3
    assert seen == [(1, {"file": "a"}, 1), (2, {"file": "b"}, 2)]


def test_a_failing_step_done_propagates_and_stops_the_flow():
    # bug: an error while recording a step is swallowed and the next step runs on an unrecorded one
    runner = Calls({"one": {"file": "a"}})

    def done(_n, _outputs):
        raise RuntimeError("disk full")

    with pytest.raises(RuntimeError, match="disk full"):
        flow.run(THREE, {"topic": "t"}, runner, "/w", lambda _l: None, step_done=done)
    assert [c[1] for c in runner.calls] == ["one"]


def test_reused_steps_do_not_ask_cancelled():
    # bug: cancelled() is asked for reused steps, so a cancel stops a resume before anything real ran
    asked = []
    lines = []

    def cancelled():
        asked.append(1)
        return True

    runner = Calls()
    result = flow.run(
        THREE,
        {"topic": "t"},
        runner,
        "/w",
        lines.append,
        cancelled=cancelled,
        first=3,
        earlier=[{}, {"file": "b"}],
    )
    assert asked == [1] and runner.calls == [] and not result.ok and result.done == 2
    assert lines[:2] == ["[1/3] reused p.a one", "[2/3] reused p.b two (mid)"]


def test_first_after_the_last_step_invokes_nothing():
    # bug: first == total + 1 runs a step or raises
    runner = Calls()
    earlier = [{"a": 1}, {"b": 2}, {"c": 3}]
    result = flow.run(THREE, {"topic": "t"}, runner, "/w", lambda _l: None, first=4, earlier=earlier)
    assert runner.calls == []
    assert result.ok and result.done == 3 and result.outputs == earlier


@pytest.mark.parametrize(
    ("first", "earlier"),
    [(0, []), (5, [{}] * 4), (2, []), (1, [{}]), (3, [{}])],
)
def test_bad_first_or_earlier_raises(first, earlier):
    # bug: a mismatched first/earlier silently runs with missing outputs
    with pytest.raises(ValueError) as e:
        flow.run(THREE, {"topic": "t"}, Calls(), "/w", lambda _l: None, first=first, earlier=earlier)
    assert "-1 earlier" not in str(e.value) and "between 1 and 4" in str(e.value)


def test_to_toml_round_trips_a_flow_and_a_template_flow():
    # bug: the stored flow text reads back as a different flow, so resume would run something else
    template = Flow(
        {"topic": {"type": "string", "required": False}},
        (Step("p.a", "one", {"topic": "{params.topic}", "n": 3, "on": True, "xs": ["a", "{work}"]}),),
        {"description": 'say "hi"', "keywords": ("a", "b c")},
    )
    for f in (THREE, template):
        assert flow.from_json(tomllib.loads(flow.to_toml(f))) == f
