"""Finding ffmpeg, also when the helper was started with a short PATH."""

import pytest

import programs
from errors import Refusal
from rig import script


def test_ffmpeg_is_found_outside_a_short_path_and_the_path_comes_first(tmp_path, monkeypatch):
    brew, own = tmp_path / "brew", tmp_path / "own"
    brew.mkdir()
    own.mkdir()
    monkeypatch.setattr(programs, "PLACES", (str(brew),))
    script(brew / "ffmpeg", "")
    script(brew / "ffprobe", "")
    assert programs.Programs(path="/usr/bin:/bin").find("ffprobe") == str(brew / "ffprobe")
    script(own / "ffmpeg", "")
    assert programs.Programs(path=str(own)).find("ffmpeg") == str(own / "ffmpeg")


def test_a_missing_ffmpeg_is_refused_with_the_command_that_installs_it(tmp_path, monkeypatch):
    monkeypatch.setattr(programs, "PLACES", ())
    monkeypatch.chdir(tmp_path)
    script(tmp_path / "ffmpeg", "")  # in the current folder, which an empty part of the PATH would mean
    with pytest.raises(Refusal, match="brew install ffmpeg") as e:
        programs.Programs(path=f":.:{tmp_path / 'none'}").find("ffmpeg")
    assert e.value.status == 501


def test_the_recorder_reads_the_microphone_by_its_index():
    assert programs.Programs(path="").source(2) == ["-f", "avfoundation", "-i", ":2"]
