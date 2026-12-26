"""`dock record` from the user's side: the real command over stdio, with a stand-in for the helper."""

import pytest

from conftest import ID, SOUND, state
from driver import EOF, LOST, SILENT

START = "Press Enter to start recording with MacBook Pro Microphone (any other text stops): "
STOP = "Press Enter to stop: "
NAME = f"recording-{ID}.m4a"


def ctrl_c(host):
    host.cancel()
    return SILENT


def after_state(dock, times):
    """An Enter that comes once the watch has asked so often."""
    def answer(host):
        dock.helper.until("/state", times)
        return ""

    return answer


# ---- before the microphone is on

@pytest.mark.parametrize("yes", ["", "y"])
def test_enter_starts_and_enter_stops_and_the_file_is_saved(dock, yes):
    saved_before_forget = []
    dock.helper.answers["/forget"] = [lambda body: (saved_before_forget.extend(dock.saved()), (200, {}))[1]]
    r = dock.run(yes, "whatever")
    assert (r.exit_code, r.asked) == (0, [START, STOP])
    assert dock.helper.paths() == ["/ready", "/start", "/stop", "/forget"]
    assert dock.helper.bodies("/start") == [{"mic": "BuiltIn", "seconds": 14400}]
    assert "14:32:05" in r.read[1] and "18:32" in r.read[1] and "14:32:05" not in r.read[0]
    assert "Ctrl-Z does not stop it" in r.read[1]
    assert r.outputs == {"file": str(dock.out / NAME), "seconds": 192.4} and f"{NAME} (3:12)" in r.text
    assert (dock.out / NAME).read_bytes() == SOUND and saved_before_forget == [NAME] == dock.saved()


@pytest.mark.parametrize("answer", ["no", "yes", " "])
def test_any_other_answer_records_nothing(dock, answer):
    r = dock.run(answer)
    assert (r.exit_code, dock.helper.paths(), dock.saved()) == (1, ["/ready"], [])
    assert "nothing was recorded" in r.text


@pytest.mark.parametrize("inputs", [{}, {"minutes": 5}])
def test_ended_input_records_nothing_and_says_that_someone_must_be_there(dock, inputs):
    r = dock.run(EOF, **inputs)
    assert (r.exit_code, dock.helper.paths()) == (1, ["/ready"]) and "someone at the keyboard" in r.text


def test_ctrl_c_at_the_start_question_records_nothing(dock):
    r = dock.run(ctrl_c)
    assert (r.exit_code, dock.helper.paths()) == (130, ["/ready"]) and "recover" not in r.text


SENSELESS = [
    ({"action": "wipe"}, ["'wipe'", "mics, recover, discard"]),
    ({"minutes": 0}, ["--minutes", "1 to 240"]),
    ({"minutes": 241}, ["1 to 240"]),
    ({"minutes": "x"}, ["1 to 240"]),
    ({"minutes": True}, ["1 to 240"]),
    ({"mic": ""}, ["--mic"]),
    ({"output": "a.mp3"}, ["--output", ".m4a"]),
    ({"action": "mics", "minutes": 5}, ["--minutes", "mics"]),
    ({"action": "recover", "output": "a.m4a"}, ["--output", "recover"]),
    ({"action": "discard", "mic": "usb"}, ["--mic", "discard"]),
]


def test_arguments_that_make_no_sense_are_refused_before_the_helper_is_asked(dock):
    for inputs, words in SENSELESS:
        r = dock.run(**inputs)
        assert (r.exit_code, dock.helper.paths()) == (2, []), inputs
        assert [w for w in words if w not in r.answer["error"]["message"]] == [], inputs


@pytest.mark.parametrize("status, reason", [
    (409, "already recording since 14:01"), (501, "ffmpeg is missing: brew install ffmpeg"), (507, "too little room")])
def test_what_the_helper_refuses_is_said_before_the_start_question(dock, status, reason):
    dock.helper.answers["/ready"] = [(status, {"error": reason})]
    r = dock.run()
    assert (r.exit_code, r.asked, dock.helper.paths()) == (1, [], ["/ready"]) and reason in r.text


@pytest.mark.parametrize("case, words", [("taken", "already exists"), ("read-only", "cannot write")])
def test_a_file_that_could_not_be_saved_is_refused_before_the_start_question(dock, case, words):
    if case == "taken":
        (dock.out / "idea.m4a").write_text("mine")
    else:
        dock.out.chmod(0o500)
    r = dock.run(output="idea.m4a")
    assert (r.exit_code, r.asked, dock.helper.bodies("/start")) == (1, [], []) and words in r.text


def test_kept_recordings_are_mentioned_before_the_start_question(dock):
    kept = [{"recording": f"2026122{n}-090000", "started": f"2026-12-2{n} 09:00:00", "seconds": 60} for n in (3, 4)]
    ready = dock.helper.answers["/ready"][0][1]
    dock.helper.answers["/ready"] = [(200, {**ready, "kept": kept})]
    r = dock.run("no")
    assert "2 interrupted recordings" in r.read[0] and "dock record recover" in r.read[0]


# ---- while it records

def test_with_minutes_a_clock_runs_and_the_file_is_saved_without_a_question(dock):
    dock.helper.answers["/state"] = [state(20.3), state(40.4), state(60, "limit")]
    dock.helper.answers["/stop"] = [dock.done(60, "limit")]
    r = dock.run("", minutes=1, output="idea.m4a")
    assert (r.exit_code, r.asked, dock.saved()) == (0, [START], ["idea.m4a"])
    assert dock.helper.bodies("/start")[0]["seconds"] == 60
    messages = [b["message"] for b in r.bars]
    assert "0:20 of 1:00, 0:40 left" in messages and "0:40 of 1:00, 0:20 left" in messages
    percents = [b["percent"] for b in r.bars]
    assert percents == sorted(percents) and percents[-1] == 100 and r.bars[-1]["done"]
    assert "4 hours" not in r.text


def test_the_limit_passed_while_the_question_was_open_is_mentioned(dock):
    dock.helper.answers["/state"] = [state(3.2), state(14400, "limit")]

    def stop(body):  # while the file is made the helper is still asked, so that no other run takes the recording
        dock.helper.until("/state", len(dock.helper.bodies("/state")) + 2)
        return dock.done(14400, "limit")

    dock.helper.answers["/stop"] = [stop]
    r = dock.run("", after_state(dock, 2))
    assert (r.exit_code, dock.saved()) == (0, [NAME])
    assert "stopped by itself at the limit of 4 hours" in r.text and "4 h 00 min" in r.text


@pytest.mark.parametrize("inputs", [{}, {"minutes": 1}])
def test_a_recorder_that_ends_midway_gives_the_audio_so_far_with_a_warning(dock, inputs):
    dock.helper.answers["/state"] = [state(3.2), state(20, "lost")]
    dock.helper.answers["/stop"] = [dock.done(20, "lost")]
    r = dock.run("", *([] if inputs else [after_state(dock, 2)]), **inputs)
    assert (r.exit_code, dock.saved()) == (0, [NAME])
    assert "stopped early" in r.text and "only the first 0:20" in r.text


def test_silence_ends_the_run_and_names_both_causes_and_what_to_do(dock):
    dock.helper.answers["/state"] = [state(0), state(2), state(2, "silent")]
    r = dock.run("")
    assert (r.exit_code, r.asked, dock.saved()) == (1, [START], [])
    assert dock.helper.paths() == ["/ready", "/start"]
    for words in ("permission", "muted", "System Settings > Privacy & Security > Microphone", "app that started dock",
                  "dock server stop dev.dock.record", "dock record mics", "MacBook Pro Microphone"):
        assert words in r.text
    assert "recover" not in r.text


def test_a_name_taken_while_recording_gives_the_next_one_and_the_run_says_so(dock):
    def stop(body):
        (dock.out / "idea.m4a").write_text("mine")
        return dock.done(5)

    dock.helper.answers["/stop"] = [stop]
    r = dock.run("", "", output="idea.m4a")
    assert r.outputs["file"] == str(dock.out / "idea-2.m4a") and (dock.out / "idea.m4a").read_text() == "mine"
    assert "idea.m4a was taken" in r.text


# ---- when it goes wrong after the start

@pytest.mark.parametrize("status, words", [(410, "that microphone is gone"), (LOST, "within 15 seconds")])
def test_a_start_that_fails_says_whether_the_microphone_can_be_on(dock, status, words):
    dock.helper.answers["/start"] = [(status, {"error": "that microphone is gone"})]
    r = dock.run("")
    assert (r.exit_code, len(r.asked), dock.saved()) == (1, 1, []) and words in r.text
    assert ("dock record recover" in r.text) == (status == LOST)


@pytest.mark.parametrize("way, exit_code", [("ctrl-c", 130), ("ctrl-c at the clock", 130), ("ended input", 1)])
def test_an_interruption_stops_the_recording_and_says_where_the_audio_is(dock, way, exit_code):
    if way == "ctrl-c at the clock":
        r = dock.start("", minutes=5)
        dock.helper.until("/state", 2)
        r.cancel()
        r.wait()
    else:
        r = dock.run("", ctrl_c if way == "ctrl-c" else EOF)
    assert (r.exit_code, dock.saved()) == (exit_code, [])
    assert dock.helper.paths() == ["/ready", "/start", "/leave"] and dock.helper.bodies("/leave") == [{"recording": ID}]
    assert "after 0:03" in r.text and "7 days" in r.text and "dock record recover" in r.text


@pytest.mark.parametrize("answer, words", [
    ((200, {"kept": False}), "nothing of it was kept"), ((LOST, {}), "goes off within 15 seconds")])
def test_an_interruption_tells_the_truth_when_nothing_was_kept_or_nobody_answered(dock, answer, words):
    dock.helper.answers["/leave"] = [answer]
    r = dock.run("", ctrl_c)
    assert r.exit_code == 130 and words in r.text


def test_when_dock_goes_away_the_recording_is_still_ended(dock):
    def gone(host):
        host.p.stdin.close()
        return SILENT

    dock.start("", gone)
    dock.helper.until("/leave")
    assert "/stop" not in dock.helper.paths()


@pytest.mark.parametrize("inputs", [{}, {"minutes": 1}])
def test_a_recording_that_ended_while_the_mac_slept_counts_as_interrupted(dock, inputs):
    if inputs:
        dock.helper.answers["/state"] = [state(3.2), state(20, "interrupted")]
    dock.helper.answers["/stop"] = [dock.done(20, "interrupted")]  # the first the plugin hears of it without a clock
    r = dock.run("", *([] if inputs else [""]), **inputs)
    assert (r.exit_code, dock.saved()) == (1, []) and "dock record recover" in r.text
    assert "/forget" not in dock.helper.paths()


@pytest.mark.parametrize("fails, left, words", [
    ("the repacking", (200, {"kept": True}), "`dock record recover` saves it"),
    ("a short copy", (200, {"kept": True}), "`dock record recover` saves it"),
    ("no file", (200, {"kept": False}), "nothing of it is kept"),
    ("no file", (410, {"error": "no such recording"}), "`dock record recover` shows whether"),
])
def test_after_a_failed_save_the_helper_is_asked_what_is_kept(dock, fails, left, words):
    dock.helper.answers["/leave"] = [left]
    if fails == "no file":
        (dock.data / "audio" / f"{ID}.m4a").unlink()
    elif fails == "a short copy":
        dock.helper.answers["/stop"] = [dock.done(5, size=len(SOUND) + 1)]
    else:
        dock.helper.answers["/stop"] = [(500, {"error": "the file could not be made"})]
    r = dock.run("", "")
    assert (r.exit_code, dock.saved(), dock.helper.paths()[-2:]) == (1, [], ["/stop", "/leave"]) and words in r.text
    assert ("7 days" in r.text) == (left[1].get("kept") is True)


def test_a_file_that_is_not_whole_is_saved_with_a_warning_and_the_original_stays_kept(dock):
    dock.helper.answers["/stop"] = [dock.done(5, whole=False)]
    r = dock.run("", "")
    assert (r.exit_code, dock.saved(), dock.helper.paths()[-2:]) == (0, [NAME], ["/stop", "/leave"])
    assert "less than was recorded" in r.text and "7 days" in r.text and "dock record discard" in r.text


@pytest.mark.parametrize("inputs", [{}, {"minutes": 1}])
def test_a_helper_that_was_restarted_is_told_in_one_message(dock, inputs):
    unknown = (410, {"error": "no such recording"})
    dock.helper.answers.update({"/stop": [unknown], "/leave": [unknown]})
    if inputs:
        dock.helper.answers["/state"] = [state(3.2), unknown]
    r = dock.run("", *([] if inputs else [""]), **inputs)
    assert (r.exit_code, dock.saved()) == (1, [])
    after = r.text.splitlines()[1:]
    assert len(after) == 1 and "was restarted" in after[0] and "dock record recover" in after[0]


def test_a_helper_that_is_gone_after_the_start_is_not_called_unapproved(dock):
    def gone(host):
        dock.helper.close()
        return ""

    r = dock.run("", gone)
    assert r.exit_code == 1 and "stopped answering" in r.text and "within 15 seconds" in r.text
    assert "plugin install" not in r.text


def test_a_saved_recording_stays_saved_when_the_helper_cannot_forget_it(dock):
    dock.helper.answers["/forget"] = [(500, {"error": "x"})]
    r = dock.run("", "")
    assert (r.exit_code, dock.saved()) == (0, [NAME]) and "dock record discard" in r.text
