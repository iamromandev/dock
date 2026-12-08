"""Which subtitle streams a video container can take."""

import pytest

from commands import run
from media.encode import keep_subtitles
from media.probe import Info
from plugkit.cancel import Failure


@pytest.mark.parametrize(("ext", "codecs", "kept"), [
    (".mkv", ["subrip", "ass", "hdmv_pgs_subtitle"], [0, 1, 2]),
    (".mp4", ["mov_text", "subrip", "ass"], [0]),
    (".mov", ["mov_text", "webvtt"], [0]),
    (".webm", ["webvtt", "mov_text"], [0]),
])
def test_only_subtitles_the_container_takes_are_kept(ext, codecs, kept):
    got = keep_subtitles(ext, [(i + 5, c) for i, c in enumerate(codecs)])
    assert [i - 5 for i, _ in got[0]] == kept
    assert len(got[1]) == len(codecs) - len(kept)


def info(subtitles=(), data_count=0, audio_offset=0.0):
    return Info(3.0, True, True, 1, 1, subtitles, data_count, audio_offset)


def said(monkeypatch):
    lines = []
    monkeypatch.setattr(run.ui, "say", lambda level, msg: lines.append((level, msg)))
    return lines


def test_mov_is_faststart_aac_in_a_mov_muxer(monkeypatch):
    cmd = run.mux("v.mov", "c.wav", None, ".mov", "o.mov", info())
    assert cmd[cmd.index("-f") + 1] == "mov" and "+faststart" in cmd
    assert cmd[cmd.index("-c:a") + 1] == "aac"


def test_webm_without_an_opus_encoder_fails(monkeypatch):
    monkeypatch.setattr(run, "have_encoder", lambda name: False)
    with pytest.raises(Failure, match="Opus"):
        run.mux("v.webm", "c.wav", None, ".webm", "o.webm", info())


def test_dropped_subtitles_are_warned_about_and_not_mapped(monkeypatch):
    lines = said(monkeypatch)
    cmd = run.mux("v.mp4", "c.wav", None, ".mp4", "o.mp4", info(subtitles=((2, "ass"), (3, "mov_text"))))
    assert any(level == "warn" and "1 subtitle" in msg for level, msg in lines)
    assert "0:2" not in cmd and "0:3" in cmd


def test_data_tracks_are_dropped_with_a_warning(monkeypatch):
    lines = said(monkeypatch)
    cmd = run.mux("v.mp4", "c.wav", None, ".mp4", "o.mp4", info(data_count=1))
    assert any(level == "warn" and "data" in msg for level, msg in lines)
    assert "0:d?" not in cmd


def test_audio_offset_delays_the_clean_audio_input():
    cmd = run.mux("v.mp4", "c.wav", None, ".mp4", "o.mp4", info(audio_offset=1.5))
    i = cmd.index("c.wav")
    assert cmd[i - 3:i - 1] == ["-itsoffset", "1.521"]


def test_mkv_maps_attachments_and_mp4_does_not():
    assert "0:t?" in run.mux("v.mkv", "c.wav", None, ".mkv", "o.mkv", info())
    assert "0:t?" not in run.mux("v.mp4", "c.wav", None, ".mp4", "o.mp4", info())
