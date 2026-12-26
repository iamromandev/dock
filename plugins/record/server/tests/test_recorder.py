"""The one recording: how it starts, and everything that ends it. The recorder is a fake ffmpeg, the clock is moved by
hand, and every end is checked to leave no process behind."""

import dataclasses
import os
import threading

import pytest

import rig
from errors import Refusal
from recorder import Recorder
from rig import BUILT_IN, USB, packed, until

ID = "20261226-143205"


@pytest.fixture
def start(recorder, fakes):
    """Starts a recording and waits until its first peaks were heard; gives its id."""
    def start(seconds=3600, **plan) -> str:
        fakes.plan(**plan)
        peaks = len(plan.get("peaks", "abc"))
        name = recorder.start(BUILT_IN, seconds)["recording"]
        until(lambda: recorder.state(name)["seconds"] >= min(peaks, seconds) or recorder.busy() is None)
        return name
    return start


@pytest.fixture
def ended(recorder, fakes):
    """Waits until the recording is over; gives why, after a check that nothing of it still runs."""
    def ended(name) -> str | None:
        until(lambda: recorder.busy() is None)
        assert fakes.alive() == []
        return recorder.state(name)["ended"]
    return ended


def files(store) -> list[str]:
    return sorted(p.name for p in store.folder.iterdir())


def refused(status, act, *args) -> str:
    with pytest.raises(Refusal) as e:
        act(*args)
    assert e.value.status == status
    return e.value.reason


def test_a_recording_runs_until_it_is_stopped_and_gives_one_file(recorder, store, fakes, ended):
    assert recorder.start(BUILT_IN, 4 * 3600) == {"recording": ID, "started": "2026-12-26 14:32:05", "until": "18:32"}
    until(lambda: recorder.state(ID)["seconds"] == 3)
    assert recorder.state(ID)["ended"] is None
    assert recorder.stop(ID) == packed(ID, 3, None)
    assert ended(ID) is None
    assert rig.mode(store.folder / f"{ID}.m4a") == 0o600


def test_ffmpeg_gets_the_index_of_the_microphone_the_limit_and_someone_to_keep_the_mac_awake(recorder, fakes, start):
    start(seconds=90)
    ((pid, *args),) = fakes.recordings()
    assert args[args.index("-i") + 1] == ":1"  # the built-in one: its place in the list, not its id
    assert args[args.index("-t") + 1] == "90"
    assert BUILT_IN not in args
    assert until(fakes.awake.read_text).split()[1:] == ["-i", "-w", str(pid)]


def test_a_recorder_that_reaches_the_limit_ends_by_itself(recorder, start, ended):
    name = start(seconds=3, code=0)
    assert ended(name) == "limit"
    assert recorder.stop(name) == packed(name, 3, "limit")


@pytest.mark.parametrize("code", [1, 0], ids=["failed", "ended early"])
def test_a_recorder_that_ends_midway_leaves_the_audio_so_far(recorder, start, ended, code):
    name = start(code=code)
    assert ended(name) == "lost"
    assert recorder.stop(name) == packed(name, 3, "lost")


def test_a_microphone_that_stops_giving_sound_is_lost(recorder, clock, start, ended):
    name = start()
    for _ in range(3):  # somebody still asks, so it is not interrupted
        clock.now += 4
        recorder.state(name)
    assert ended(name) == "lost"
    assert recorder.stop(name)["seconds"] == 3.0


@pytest.mark.parametrize("plan", [{"peaks": ["-inf"] * 3}, {"peaks": [-90.1, "-inf", -120]}, {"peaks": [], "code": 1},
                                  {"peaks": ["-inf"], "code": 1}],
                         ids=["digital silence", "nearly", "failed before a sound", "failed in silence"])
def test_no_permission_ends_as_silent_and_keeps_nothing(recorder, store, start, ended, plan):
    name = start(**plan)
    assert ended(name) == "silent"
    assert files(store) == []
    refused(410, recorder.stop, name)


def test_a_microphone_that_gives_nothing_for_four_seconds_is_silent(recorder, store, clock, start, ended):
    name = start(peaks=[], deaf=True)
    clock.now += 3.9
    assert recorder.state(name) == {"seconds": 0, "ended": None}
    clock.now += 0.2
    assert ended(name) == "silent"
    assert files(store) == []


@pytest.mark.parametrize("peaks", [[-73, -74, -73], ["-inf", "-inf", -80], [-40, "-inf", "-inf", "-inf"]],
                         ids=["a quiet room", "sound in the third second", "silence after sound"])
def test_a_quiet_microphone_goes_on(recorder, start, peaks):
    name = start(peaks=peaks)
    assert recorder.state(name) == {"seconds": len(peaks), "ended": None}
    assert recorder.busy() == "2026-12-26 14:32:05"


def test_a_recorder_that_ignores_the_stop_is_killed(recorder, start, ended):
    name = start(deaf=True)
    assert recorder.stop(name)["seconds"] == 3.0
    assert ended(name) is None


def test_leaving_ends_the_recording_and_keeps_its_audio(recorder, store, start, ended):
    name = start()
    assert recorder.leave(name) == {"kept": True}
    assert ended(name) == "interrupted"
    assert [k["recording"] for k in store.kept()] == [name]


def test_leaving_before_there_is_any_audio_keeps_nothing(recorder, store, start, ended):
    name = start(peaks=[])
    assert recorder.leave(name) == {"kept": False}
    assert ended(name) == "interrupted"
    assert files(store) == []


def test_audio_that_comes_after_the_answer_that_nothing_is_kept_is_deleted(recorder, store, fakes, start, ended):
    name = start(peaks=[], late=True)
    until(lambda: files(store) and (store.folder / files(store)[0]).stat().st_size)  # so SIGINT is waited for
    assert recorder.leave(name) == {"kept": False}
    assert recorder.busy()
    (fakes.folder / "go").touch()  # now ffmpeg writes a piece and ends
    assert ended(name) == "interrupted"
    assert files(store) == []


def test_a_recording_is_in_use_while_somebody_asks_about_it_also_after_its_end(recorder, clock, start, ended):
    name = start(seconds=3, code=0)
    assert (ended(name), recorder.in_use()) == ("limit", {name})
    clock.now += 9
    recorder.state(name)
    clock.now += 9
    assert recorder.in_use() == {name}
    clock.now += 2
    assert recorder.in_use() == set()
    recorder.state(name)
    assert recorder.in_use() == {name}
    assert (recorder.leave(name), recorder.in_use()) == ({"kept": True}, set())


def test_a_file_much_shorter_than_what_was_heard_is_not_whole(recorder, fakes, start):
    name = start(peaks=[-20] * 7)
    fakes.plan(cut=20 + 116)
    assert recorder.stop(name) == packed(name, 1, None, whole=False)


def test_a_recording_nobody_asks_about_ends_after_ten_seconds_and_is_kept(recorder, store, clock, start, ended):
    name = start()
    clock.now += 9.9
    recorder.state(name)
    clock.now += 9.9
    assert recorder.state(name)["ended"] is None
    clock.now += 10.1  # from here on only the helper's own watch can end it
    until(lambda: recorder.busy() is None)
    assert ended(name) == "interrupted"
    assert [k["recording"] for k in store.kept()] == [name]


def test_the_first_question_after_a_sleep_finds_the_recording_interrupted(recorder, clock, start, ended, monkeypatch):
    monkeypatch.setattr("recorder.TICK", 3600)  # as if the question came before the watch looked
    name = start()
    clock.now += 600
    assert recorder.state(name)["ended"] == "interrupted"
    assert ended(name) == "interrupted"


def test_a_stop_after_a_sleep_finds_the_recording_interrupted(recorder, clock, start, monkeypatch):
    monkeypatch.setattr("recorder.TICK", 3600)
    name = start()
    clock.now += 600
    assert recorder.stop(name) == packed(name, 3, "interrupted")


def test_a_second_recording_is_refused_with_the_start_time_and_the_first_goes_on(recorder, fakes, start):
    name = start()
    assert "2026-12-26 14:32:05" in refused(409, recorder.start, USB, 60)
    refused(409, recorder.forget, name)
    assert recorder.state(name)["ended"] is None
    assert len(fakes.recordings()) == 1


def test_two_starts_at_once_give_one_recording(recorder, fakes):
    results = []

    def attempt():
        try:
            results.append(recorder.start(BUILT_IN, 60)["recording"])
        except Refusal as e:
            results.append(e.status)

    threads = [threading.Thread(target=attempt) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(20)
    assert sorted(results, key=str) == [ID, 409, 409, 409]


def test_a_microphone_that_is_gone_starts_nothing(recorder, store, fakes):
    for mic in ("gone", "-i", ":0", ""):
        refused(410, recorder.start, mic, 60)
    assert (fakes.recordings(), store.kept()) == ([], [])


def test_nothing_starts_when_the_one_who_asked_went_away_while_the_file_was_made(recorder, store, fakes, monkeypatch):
    create, made = store.create, []

    def slow():
        made.append(create())
        return made[0]

    monkeypatch.setattr(store, "create", slow)
    refused(410, recorder.start, BUILT_IN, 60, lambda: not made)
    assert (fakes.recordings(), store.kept()) == ([], [])


def test_without_its_guard_nothing_is_recorded(recorder, store, fakes, clock):
    unguarded = Recorder(store, dataclasses.replace(fakes.programs, shell="/none/sh"), clock)
    try:
        with pytest.raises(FileNotFoundError):
            unguarded.start(BUILT_IN, 60)
        assert (fakes.recordings(), files(store), unguarded.busy()) == ([], [], None)
    finally:
        unguarded.close()


def test_a_repack_holds_up_neither_a_start_nor_a_question_nor_a_leave(recorder, fakes, start):
    first = start(seconds=3, code=0)
    fakes.plan(hold=8)
    thread = threading.Thread(target=recorder.stop, args=(first,))
    thread.start()
    until((fakes.folder / "holding").exists)
    fakes.plan()
    name = recorder.start(BUILT_IN, 60)["recording"]
    until(lambda: recorder.state(name)["seconds"] == 3)
    assert recorder.leave(name) == {"kept": True}
    assert thread.is_alive()
    (fakes.folder / "go").touch()
    thread.join(20)


def test_a_recorder_that_cannot_be_started_leaves_no_file(recorder, store, fakes, monkeypatch):
    real = rig.Programs.find
    names = iter(["ffmpeg", "nothing"])  # it is gone between the list and the start
    monkeypatch.setattr(rig.Programs, "find", lambda self, name: str(fakes.folder / next(names)))
    with pytest.raises(FileNotFoundError):
        recorder.start(BUILT_IN, 60)
    monkeypatch.setattr(rig.Programs, "find", real)
    assert (files(store), recorder.busy()) == ([], None)


def test_a_disk_that_takes_no_more_ends_the_recording(recorder, store, fakes, ended, monkeypatch):
    create = store.create

    def unwritable():
        name, fd = create()
        os.close(fd)
        return name, os.open(os.devnull, os.O_RDONLY)

    monkeypatch.setattr(store, "create", unwritable)
    fakes.plan(code=1)
    name = recorder.start(BUILT_IN, 60)["recording"]
    assert ended(name) == "lost"


def test_a_helper_that_stops_ends_its_recording_keeps_it_and_starts_no_other(recorder, store, start, ended):
    name = start()
    recorder.close()
    assert ended(name) == "interrupted"
    assert [k["recording"] for k in store.kept()] == [name]
    refused(409, recorder.start, BUILT_IN, 60)


def test_an_unknown_recording_is_refused(recorder):
    for act in (recorder.state, recorder.stop, recorder.leave, recorder.forget):
        refused(410, act, "20200101-000000")
