"""What the list screen of the cross app needs: rows beside the printed text, a microphone by its id, and questions
that one button answers."""

import re
import threading
import time
import tomllib
from pathlib import Path

import pytest
from conftest import state
from driver import EOF

PLUGIN = Path(__file__).resolve().parents[2]
ONE, TWO = "20261224-090000", "20261225-101500-2"
KEPT = [["2026-12-24 09:00:00", "1:01"], ["2026-12-25 10:15:00", "1 h 05 min"]]
LEFT = {"recording": TWO, "started": "2026-12-25 10:15:00", "seconds": 3900}
APP = tomllib.loads((PLUGIN / "plugin.toml").read_text())["app"]
TABS = {tab["title"]: tab for tab in APP["tabs"]}


def filled(run, row):
    """The inputs the app sends for a run of [app]: each {Column} replaced once by the row's value."""
    return {k: re.sub(r"\{([^{}]+)\}", lambda m: row[m[1]], v) if isinstance(v, str) else v for k, v in run.items()}


def rows(run):
    """The rows of each `rows` message, with its table id; the columns must be those that [app] declares."""
    tables = tomllib.loads((PLUGIN / "plugin.toml").read_text())["app"]["tables"]
    for sent in run.rows:
        assert sent["columns"] == tables[sent["id"]]
    return [(sent["id"], sent["rows"]) for sent in run.rows]


@pytest.fixture
def kept(dock):
    """A helper with two kept recordings, which lists only the second one from the second time on."""
    both = [{"recording": ONE, "started": "2026-12-24 09:00:00", "seconds": 61.5}, LEFT]
    dock.helper.answers["/kept"] = [(200, {"kept": both, "busy": False}), (200, {"kept": [LEFT], "busy": False})]
    dock.helper.answers["/pack"] = [lambda body: dock.done(61.5, None, body["recording"])]
    dock.audio(ONE)
    dock.audio(TWO)
    return dock


def test_mics_sends_each_microphone_with_its_id(dock):  # R31
    # Bug caught: no id for the button to pass, or the default one is not marked.
    r = dock.run(action="mics")
    assert rows(r) == [("mics", [["BuiltIn", "MacBook Pro Microphone", "Default"],
                                 ["usb1", "Yeti USB \\x1b[2J", ""], ["teams", "Microsoft Teams Audio", ""]])]


def test_the_device_records_and_both_questions_are_answered_by_a_button(dock):  # AC22, AC23, NFR8
    # Bug caught: another microphone, a changed prompt, or a clock that does not start at the helper's time.
    dock.helper.answers["/state"] = [state(63.0)]
    r = dock.run("", "", device="usb1")
    assert (r.exit_code, dock.helper.bodies("/start")[0]["mic"]) == (0, "usb1")
    assert r.questions == [
        {"prompt": "Press Enter to start recording with Yeti USB \\x1b[2J (any other text stops): ",
         "kind": "button", "label": "Start", "message": "Record with Yeti USB \\x1b[2J?"},
        {"prompt": "Press Enter to stop: ", "kind": "button", "label": "Stop", "elapsed": 63.0,
         "message": "Recording with Yeti USB \\x1b[2J. It stops by itself at 18:32 at the latest.",
         "cancel": "The recording stops and is kept on this Mac for 7 days."},
    ]


def test_a_device_that_is_gone_fails_and_no_other_microphone_is_used(dock):  # AC27
    # Bug caught: the id is matched like a name, so a microphone with it in its id or name records instead.
    others = [{"id": "usb10", "name": "usb1", "default": True}, {"id": "USB1", "name": "Mic usb1", "default": False}]
    dock.helper.answers["/ready"] = [(200, {"mics": others, "kept": []})]
    r = dock.run(device="usb1")
    assert (r.exit_code, r.asked, dock.helper.paths()) == (1, [], ["/ready"])
    assert r.text == "that microphone is not connected any more. Connected now: usb1, Mic usb1\n"


def test_two_microphones_with_one_id_record_nothing(dock):  # AC27
    # Bug caught: one of the two is taken, or the message says that the microphone is gone.
    twins = [{"id": "usb1", "name": "Left", "default": True}, {"id": "usb1", "name": "Right", "default": False}]
    dock.helper.answers["/ready"] = [(200, {"mics": twins, "kept": []})]
    r = dock.run(device="usb1")
    assert (r.exit_code, r.asked, dock.helper.paths()) == (1, [], ["/ready"])
    assert r.text == "more than one microphone has this id, so they cannot be told apart: Left, Right\n"


@pytest.mark.parametrize("inputs", [{"device": "usb1", "mic": "usb"}, {"device": "usb1", "action": "mics"},
                                    {"device": " "}])
def test_a_device_that_does_not_fit_is_refused_before_the_helper_is_asked(dock, inputs):
    # Bug caught: one of the two choices is silently ignored.
    r = dock.run(**inputs)
    assert (r.exit_code, r.asked, dock.helper.paths()) == (2, [], [])


def test_kept_lists_the_recordings_and_neither_saves_nor_deletes(kept):  # AC26, R33
    # Bug caught: the action saves or deletes, or asks something.
    r = kept.run(action="kept")
    assert (r.exit_code, r.asked, kept.saved(), kept.helper.paths()) == (0, [], [], ["/kept"])
    assert rows(r) == [("kept", KEPT)]
    assert r.text.splitlines() == ["2026-12-24 09:00:00  1:01", "2026-12-25 10:15:00  1 h 05 min"]


@pytest.mark.parametrize("action", ["kept", "recover", "discard"])
def test_with_nothing_kept_the_rows_are_empty(dock, action):  # AC26
    # Bug caught: the screen keeps recordings that are no longer there.
    assert rows(dock.run(action=action)) == [("kept", [])]


@pytest.mark.parametrize("action, answers, fails", [
    ("recover", (), False), ("recover", (), True), ("discard", ("y",), False), ("discard", ("y",), True),
])
def test_after_recover_and_discard_the_list_is_sent_again(kept, action, answers, fails):  # AC26
    # Bug caught: the list stays as it was, above all after a run in which one recording failed.
    if fails:
        failed = (500, {"error": "x"})
        path = "/pack" if action == "recover" else "/forget"
        kept.helper.answers[path] = [failed, *kept.helper.answers[path]]
    r = kept.run(*answers, action=action)
    assert (r.exit_code, rows(r)) == (int(fails), [("kept", KEPT[1:])])


@pytest.mark.parametrize("answer", ["n", EOF])
def test_delete_all_without_a_yes_deletes_nothing_and_keeps_the_list(kept, answer):  # AC26
    # Bug caught: a no empties the list on the screen.
    r = kept.run(answer, action="discard")
    assert (kept.helper.bodies("/forget"), rows(r)) == ([], [] if answer is EOF else [("kept", KEPT)])


@pytest.mark.parametrize("again", [(500, {"error": "x"}), (200, {})])
def test_a_list_that_cannot_be_read_again_does_not_fail_a_good_run(kept, again):
    # Bug caught: everything is saved, and the run still ends with an error.
    kept.helper.answers["/kept"][1] = again
    r = kept.run(action="recover")
    assert (r.exit_code, len(kept.saved()), r.rows) == (0, 2, [])


# ---- the runs that [app] declares, filled from rows the command sent, as the app does

def test_the_record_button_of_a_row_records_with_that_microphone(dock):  # R32
    # Bug caught: the button names the microphone by its shown name, which the other one's name contains.
    found = [{"id": "one", "name": "USB  Mic", "default": False}, {"id": "two", "name": "USB Mic Pro", "default": True}]
    dock.helper.answers["/mics"] = [(200, {"mics": found})]
    dock.helper.answers["/ready"] = [(200, {"mics": found, "kept": []})]
    listed = dock.run(**APP["start"])
    ((table, sent),) = rows(listed)
    row = dict(zip(APP["tables"][table], sent[0], strict=True))
    (button,) = TABS["Microphones"]["buttons"]
    r = dock.run("", "", **filled(button["run"], row))
    assert (r.exit_code, [body["mic"] for body in dock.helper.bodies("/start")]) == (0, ["one"])


def test_each_tab_loads_its_list_when_it_is_opened(kept):  # R31
    # Bug caught: a tab stays empty, or opening it does something besides listing.
    for title, table in (("Microphones", "mics"), ("Interrupted", "kept")):
        tab = TABS[title]
        r = kept.run(**tab["open_run"])
        assert (r.exit_code, r.asked, kept.saved()) == (0, [], [])
        assert [name for name, sent in rows(r) if sent] == [tab["table"]] == [table]


@pytest.mark.parametrize("label, answers, left", [("Save all", (), 2), ("Delete all", ("y",), 0)])
def test_the_buttons_of_the_interrupted_list_save_and_delete(kept, label, answers, left):  # R33
    # Bug caught: a button runs another action.
    run = next(a["run"] for a in TABS["Interrupted"]["actions"] if a["label"] == label)
    r = kept.run(*answers, **run)
    assert (r.exit_code, len(kept.saved())) == (0, left)
    assert [body["recording"] for body in kept.helper.bodies("/forget")] == [ONE, TWO]


# ---- the list is read again once the work is done

@pytest.fixture
def held(kept):
    """As `kept`, but the helper does not answer the second request for the list until the test is over."""
    release = threading.Event()
    kept.helper.answers["/kept"][1] = lambda body: (release.wait(60), (200, {"kept": [], "busy": False}))[1]
    yield kept
    release.set()


@pytest.mark.parametrize("action, answers, said", [("discard", ("y",), "Deleted 2 recordings."),
                                                   ("recover", (), "Saved recording-20261225-101500-2.m4a")])
def test_a_helper_that_hangs_on_that_read_does_not_hide_the_work_for_long(held, action, answers, said):
    # Bug caught: the run ends only after the 30 seconds of an ordinary request.
    started = time.monotonic()
    r = held.run(*answers, action=action)
    assert (r.exit_code, said in r.text, r.rows) == (0, True, []) and time.monotonic() - started < 20


@pytest.mark.parametrize("action, answers, fails, said, exit_code", [
    ("discard", ("y",), False, "Deleted 2 recordings.", 0),
    ("recover", (), False, "Saved recording-20261225-101500-2.m4a", 0),
    ("recover", (), True, "Saved recording-20261225-101500-2.m4a", 1),
])
def test_a_cancel_during_that_read_keeps_what_was_said_and_how_the_run_ends(held, action, answers, fails, said,
                                                                            exit_code):
    # Bug caught: the work is said only after the read, or the run ends as cancelled and loses what failed.
    if fails:
        held.helper.answers["/pack"].insert(0, (500, {"error": "x"}))
    r = held.start(*answers, action=action)
    held.helper.until("/kept", 2)
    r.until_said(said)
    r.cancel()
    r.wait()
    assert r.exit_code == exit_code and ("1 of 2" in r.text) == fails
