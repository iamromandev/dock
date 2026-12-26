"""The real command with the real helper, which runs a fake ffmpeg: both sides read the same requests the same way."""

import threading

import pytest

import rig
import serve
from driver import SILENT, Host


class Whole:
    def __init__(self, folder):
        self.data, self.out = folder / "data", folder / "out"
        self.out.mkdir()
        self.fakes, self.clock = rig.Fakes(folder / "bin"), rig.Clock()
        self.helper = serve.make_server(0, self.data, self.fakes.programs, self.clock, "darwin",
                                        now=lambda: rig.NOW, free=lambda folder: 10**12)
        self.thread = threading.Thread(target=self.helper.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        self.thread.start()
        self.runs: list[Host] = []

    def start(self, *answers, **inputs) -> Host:
        self.runs.append(Host(f"http://127.0.0.1:{self.helper.server_port}", self.data, self.out, inputs, answers))
        return self.runs[-1]

    def run(self, *answers, **inputs) -> Host:
        return self.start(*answers, **inputs).wait()

    def files(self) -> tuple[list[str], list[str]]:
        """What is in the user's folder, and what the helper keeps."""
        return sorted(p.name for p in self.out.iterdir()), sorted(p.name for p in (self.data / "audio").iterdir())

    def close(self):
        for r in self.runs:
            r.p.kill()
            r.p.wait(10)
        self.helper.shutdown()
        self.helper.server_close()
        assert self.fakes.alive() == []


@pytest.fixture
def whole(tmp_path):
    w = Whole(tmp_path)
    yield w
    w.close()


def ctrl_c(host):
    host.cancel()
    return SILENT


def test_a_recording_ends_up_in_the_folder_and_nowhere_else(whole):
    r = whole.run("", "")
    assert r.exit_code == 0, r.text
    assert r.outputs == {"file": str(whole.out / "recording-20261226-143205.m4a"), "seconds": 3.0}
    assert whole.files() == (["recording-20261226-143205.m4a"], [])
    assert "MacBook Pro Microphone" in r.asked[0]
    assert whole.fakes.recordings()[0][-3:] == ["-f", "mp4", "pipe:1"]
    assert whole.fakes.alive() == []


def test_no_answer_means_no_recorder(whole):
    assert whole.run("no").exit_code == 1
    assert whole.fakes.recordings() == []


def test_ctrl_c_switches_the_recorder_off_and_recover_saves_what_it_had(whole):
    r = whole.run("", ctrl_c)
    assert r.exit_code == 130
    assert whole.fakes.alive() == []
    assert "dock record recover" in r.text
    assert whole.files()[0] == []
    r = whole.run(action="recover")
    assert r.exit_code == 0, r.text
    assert whole.files() == (["recording-20261226-143205.m4a"], [])


def test_a_plugin_that_is_killed_leaves_no_recorder_behind(whole):
    r = whole.start("", lambda host: SILENT)
    rig.until(lambda: len(r.asked) == 2)
    r.p.kill()
    r.p.wait(10)
    assert whole.fakes.alive()
    assert "try again in 10 seconds" in whole.run(action="recover").text
    whole.clock.now += 11  # nobody asks for the state any more
    rig.until(lambda: not whole.fakes.alive())
    whole.run("n", action="discard")
    assert whole.files()[1] != []
    assert whole.run("y", action="discard").exit_code == 0
    assert whole.files() == ([], [])


def test_a_copy_the_helper_could_not_delete_can_be_discarded_at_once(whole, monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(whole.helper.store, "forget", lambda name: 1 / 0)
        r = whole.run("", "")
    assert r.exit_code == 0 and "dock record discard" in r.text
    assert "Deleted 1 recording" in whole.run("y", action="discard").text  # without moving the clock
    assert whole.files() == (["recording-20261226-143205.m4a"], [])


def test_silence_is_told_and_leaves_nothing(whole):
    whole.fakes.plan(peaks=["-inf"] * 3)
    r = whole.run("")
    assert r.exit_code == 1
    assert "gave no sound at all" in r.text + str(r.answer)
    assert whole.files() == ([], [])
