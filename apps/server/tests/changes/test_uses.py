"""`Uses`: a plugin is never changed while a run needs it, and never run while it is changed."""

from src.client.uses import Hold, Uses


def held(answer) -> Hold:
    assert isinstance(answer, Hold), answer
    return answer


def test_a_run_and_a_change_of_one_plugin_exclude_each_other_until_released():
    # bug: one side does not see the other, a second run is refused, or one run's end frees the plugin of another
    uses = Uses()
    first, second = held(uses.run(["a"])), held(uses.run(["a", "b"]))
    assert uses.change("a") == "a" and uses.change("b") == "b"
    first.release()
    first.release()  # may come twice: it must not take the second run's claim
    assert uses.change("a") == "a"
    second.release()
    change = held(uses.change("a"))
    assert uses.run(["b", "a"]) == "a" and uses.change("a") == "a"
    held(uses.change("b")).release()  # the refused run kept nothing
    change.release()
    held(uses.run(["a"]))


def test_what_a_run_needs_is_added_to_its_claim_or_refused_whole():
    # bug: a needed plugin is not protected, stays claimed after the run, or half of a refused list does
    uses = Uses()
    run, change = held(uses.run(["a"])), held(uses.change("c"))
    assert run.add(["b", "c"]) == "c"
    held(uses.change("b")).release()
    change.release()
    assert run.add(["b", "c", "b"]) is None
    assert uses.change("b") == "b" and uses.change("c") == "c"
    run.release()
    for plugin in ("a", "b", "c"):
        held(uses.change(plugin))
