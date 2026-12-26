"""`dock record recover` and `dock record discard`, with a stand-in for the helper."""

import threading

import pytest

from driver import EOF

ONE, TWO = "20261224-090000", "20261225-101500-2"
FILES = [f"recording-{ONE}.m4a", f"recording-{TWO}.m4a"]


@pytest.fixture
def kept(dock):
    """A helper with two kept recordings."""
    seconds = {ONE: 61.5, TWO: 3900}
    dock.helper.answers["/kept"] = [(200, {"kept": [
        {"recording": ONE, "started": "2026-12-24 09:00:00", "seconds": 61.5},
        {"recording": TWO, "started": "2026-12-25 10:15:00", "seconds": 3900}], "busy": False})]
    dock.helper.answers["/pack"] = [lambda body: dock.done(seconds[body["recording"]], None, body["recording"])]
    dock.audio(ONE)
    dock.audio(TWO)
    return dock


def forgotten(dock):
    return [body["recording"] for body in dock.helper.bodies("/forget")]


def test_recover_saves_all_and_forgets_each_only_once_it_is_saved(kept):
    saved = []
    kept.helper.answers["/forget"] = [lambda body: (saved.append(kept.saved()), (200, {}))[1]]
    r = kept.run(action="recover")
    assert (r.exit_code, r.asked, kept.saved()) == (0, [], FILES)
    assert r.outputs == {"files": [str(kept.out / f) for f in FILES]}
    assert f"{FILES[0]} (1:01)" in r.text and f"{FILES[1]} (1 h 05 min)" in r.text
    assert (forgotten(kept), saved) == ([ONE, TWO], [FILES[:1], FILES])


@pytest.mark.parametrize("why", ["not repacked", "no file", "forgotten"])
def test_one_that_cannot_be_saved_does_not_stop_the_other_and_is_not_called_kept_when_it_is_gone(kept, why):
    if why == "no file":
        (kept.data / "audio" / f"{ONE}.m4a").unlink()
    else:
        failed = (500, {"error": "no room"}) if why == "not repacked" else (410, {"error": "no such recording"})
        kept.helper.answers["/pack"].insert(0, failed)
    r = kept.run(action="recover")
    assert (r.exit_code, kept.saved(), forgotten(kept)) == (1, FILES[1:], [TWO]) and "1 of 2" in r.text
    assert ("still kept" in r.text) == ("dock record discard" in r.text) == (why == "not repacked")


def test_one_that_is_not_whole_is_saved_and_its_original_stays_kept(kept):
    kept.helper.answers["/pack"].insert(0, kept.done(5, None, ONE, whole=False))
    r = kept.run(action="recover")
    assert (r.exit_code, kept.saved(), forgotten(kept)) == (0, FILES, [TWO])
    assert "less than was recorded" in r.text and "dock record discard" in r.text


@pytest.mark.parametrize("action", ["recover", "discard"])
def test_with_nothing_kept_it_says_so(dock, action):
    r = dock.run(action=action)
    assert (r.exit_code, r.asked, dock.helper.paths()) == (0, [], ["/kept"]) and "No interrupted recording" in r.text


def test_ctrl_c_while_recovering_says_that_the_rest_is_still_kept(kept):
    def pack(body):
        r.cancel()
        return kept.done(5, None, ONE)

    kept.helper.answers["/kept"].insert(0, lambda body: (ready.wait(10), kept.helper.answers["/kept"][-1])[1])
    kept.helper.answers["/pack"] = [pack]
    ready = threading.Event()  # `r` must be there before the helper cancels it
    r = kept.start(action="recover")
    ready.set()
    r.wait()
    assert (r.exit_code, forgotten(kept)) == (130, []) and "still kept" in r.text


@pytest.mark.parametrize("answer, exit_code", [("n", 0), ("", 0), (EOF, 1)])
def test_discard_deletes_nothing_without_a_yes(kept, answer, exit_code):
    r = kept.run(answer, action="discard")
    assert (r.exit_code, forgotten(kept)) == (exit_code, []) and "othing was deleted" in r.text


def test_discard_lists_what_it_deletes_and_deletes_that_after_a_yes(kept):
    r = kept.run("y", action="discard")
    assert "2026-12-24 09:00:00  1:01" in r.read[0] and "2026-12-25 10:15:00  1 h 05 min" in r.read[0]
    assert r.questions == [{"prompt": "Delete 2 recordings for good? [y/N] ", "kind": "confirm"}]
    assert (r.exit_code, forgotten(kept), r.outputs) == (0, [ONE, TWO], {"deleted": 2})


def test_discard_goes_on_after_one_that_cannot_be_deleted(kept):
    kept.helper.answers["/forget"] = [(500, {"error": "x"}), (410, {"error": "gone"})]
    r = kept.run("y", action="discard")
    assert (r.exit_code, forgotten(kept)) == (1, [ONE, TWO]) and "1 of 2" in r.text


@pytest.mark.parametrize("action", ["recover", "discard"])
def test_one_that_still_runs_or_is_being_saved_is_mentioned(dock, action):
    dock.helper.answers["/kept"] = [(200, {"kept": [], "busy": True})]
    r = dock.run(action=action)
    assert r.exit_code == 0 and "try again in 10 seconds" in r.text and "No interrupted recording" not in r.text


def test_one_without_any_sound_is_not_worth_another_try(kept):
    kept.helper.answers["/kept"][0][1]["kept"][0]["seconds"] = 0
    kept.helper.answers["/pack"].insert(0, (500, {"error": "the audio could not be made into a file"}))
    r = kept.run(action="recover")
    assert (r.exit_code, kept.saved()) == (1, FILES[1:])
    assert "holds no sound that can be read" in r.text and "run `dock record recover` again" not in r.text + str(r.answer)
