"""Reading the audio as float samples, with a cap on the bytes read."""

import pytest

from conftest import make_audio, needs_ffmpeg
from media import pcm
from plugkit.cancel import Failure

pytestmark = needs_ffmpeg


class Call:
    def track(self, proc):
        pass

    def cancelled(self):
        return False


def test_extract_reads_the_samples_under_the_cap(tmp_path):
    make_audio(tmp_path / "a.wav", seconds=1, rate=48000)
    assert len(pcm.extract(str(tmp_path / "a.wav"), 1, Call(), 48000 * 4)) == 48000


def test_extract_refuses_more_than_the_cap_instead_of_reading_it_all(tmp_path):
    make_audio(tmp_path / "a.wav", seconds=1, rate=48000)
    with pytest.raises(Failure, match="longer"):
        pcm.extract(str(tmp_path / "a.wav"), 1, Call(), 48000 * 4 - 1)
