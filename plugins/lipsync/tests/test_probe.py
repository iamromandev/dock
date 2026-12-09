import pytest
from conftest import ff, make_audio, make_video, needs_ffmpeg

from media.probe import probe
from plugkit.cancel import Failure


class Call:
    def cancelled(self):
        return False

    def track(self, proc):
        pass


pytestmark = needs_ffmpeg


def test_video_info_has_the_average_rate_and_size(tmp_path):
    # catches: a rounded rate (23.976 read as 24) or a size read from the wrong stream (AC5 depends on both)
    path = tmp_path / "v.mp4"
    make_video(path, seconds=2, rate="24000/1001", size="64x48", audio=True)
    info = probe(str(path), "v.mp4", Call())
    assert (info.has_video, info.has_audio, (info.width, info.height), info.variable) == (
        True,
        True,
        (64, 48),
        False,
    )
    assert info.fps == pytest.approx(24000 / 1001, rel=1e-4)
    assert info.video_seconds == pytest.approx(2.0, abs=0.1)


def test_rotation_in_the_metadata_swaps_the_size(tmp_path):
    # catches: a portrait phone video read as landscape, so the 4K check and the frame size are wrong
    src, path = tmp_path / "src.mp4", tmp_path / "r.mp4"
    make_video(src, size="64x48")
    ff("-display_rotation", "90", "-i", str(src), "-c", "copy", str(path))
    info = probe(str(path), "r.mp4", Call())
    assert (info.width, info.height) == (48, 64)


def test_variable_frame_rate_is_flagged(tmp_path):
    # catches: a VFR clip passing as constant, so the normalisation warning never shows (spec edge case)
    path = tmp_path / "vfr.mp4"
    make_video(path, seconds=3, rate=30, extra=["-vf", "setpts='PTS*(1+0.5*sin(N))'", "-fps_mode", "vfr"])
    assert probe(str(path), "vfr.mp4", Call()).variable


def test_audio_file_has_no_video_and_a_non_media_file_is_refused(tmp_path):
    # catches: an audio file accepted as the video, and ffprobe noise passed on as the error (R2)
    make_audio(tmp_path / "a.wav")
    info = probe(str(tmp_path / "a.wav"), "a.wav", Call())
    assert (info.has_video, info.has_audio, info.duration > 1.9) == (False, True, True)
    (tmp_path / "x.mp4").write_bytes(b"not media at all")
    with pytest.raises(Failure, match="not an audio or video file"):
        probe(str(tmp_path / "x.mp4"), "x.mp4", Call())


def test_video_without_audio_says_so(tmp_path):
    make_video(tmp_path / "v.mp4")
    assert probe(str(tmp_path / "v.mp4"), "v.mp4", Call()).has_audio is False
