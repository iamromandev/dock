"""Writing the clean audio to disk."""

from array import array

import pytest

from media import wav
from plugkit.cancel import Cancelled


def test_write_streams_to_the_file_without_building_the_whole_wav(tmp_path, monkeypatch):
    samples = array("f", [0.25] * 2000)
    expected = wav.pack(samples, 2)
    monkeypatch.setattr(wav, "pack", lambda *a, **k: pytest.fail("write built the whole WAV in memory"))
    wav.write(str(tmp_path / "x.wav"), samples, 2)
    assert (tmp_path / "x.wav").read_bytes() == expected


def test_write_stops_when_asked(tmp_path):
    def stop():
        raise Cancelled()

    with pytest.raises(Cancelled):
        wav.write(str(tmp_path / "x.wav"), array("f", [0.0] * 10), 1, stop)
