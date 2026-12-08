"""The denoise command over stdio with real ffmpeg and a stand-in server that echoes the audio."""

import subprocess

import pytest

from conftest import (chapter_titles, ff, loudness, make_audio, make_video, needs_ffmpeg, probe, stream_info,
                      stream_start, streams, video_packets)

pytestmark = needs_ffmpeg


def encoders():
    return subprocess.run(["ffmpeg", "-hide_banner", "-encoders"], capture_output=True, text=True).stdout


def ok(h, answer):
    assert answer["result"]["exit_code"] == 0, h.said()


def test_wav_becomes_clean_wav_and_nothing_else_is_left(host):
    h = host()
    make_audio(h.inn / "a.wav")
    ok(h, h.run({"file": "a.wav"}))
    assert h.files() == ["a.clean.wav"]  # no .part
    assert h.leftovers() == []  # the temp folder is gone


def test_default_target_is_minus_16_and_lufs_sets_another(host):
    h = host()
    make_audio(h.inn / "a.wav")
    ok(h, h.run({"file": "a.wav"}))
    assert loudness(h.cwd / "a.clean.wav") == pytest.approx(-16, abs=1)
    ok(h, h.run({"file": "a.wav", "lufs": -14, "output": "loud.wav"}))
    assert loudness(h.cwd / "loud.wav") == pytest.approx(-14, abs=1)


def test_lufs_out_of_range_is_refused_and_writes_nothing(host):
    h = host()
    make_audio(h.inn / "a.wav")
    answer = h.run({"file": "a.wav", "lufs": -40})
    assert "error" in answer or answer["result"]["exit_code"] != 0
    assert "lufs" in (h.said() + str(answer)).lower()
    assert h.files() == []


def test_no_normalize_keeps_the_loudness(host):
    h = host()
    make_audio(h.inn / "a.wav")
    ok(h, h.run({"file": "a.wav", "no_normalize": True}))
    assert loudness(h.cwd / "a.clean.wav") == pytest.approx(loudness(h.inn / "a.wav"), abs=1)


def test_an_existing_clean_file_is_never_overwritten(host):
    h = host()
    make_audio(h.inn / "a.wav")
    (h.cwd / "a.clean.wav").write_bytes(b"mine")
    ok(h, h.run({"file": "a.wav"}))
    assert h.files() == ["a.clean-2.wav", "a.clean.wav"]
    assert (h.cwd / "a.clean.wav").read_bytes() == b"mine"


@pytest.mark.parametrize("channels", [1, 2])
def test_channels_and_48_khz_are_kept(host, channels):
    h = host()
    make_audio(h.inn / "a.wav", channels=channels, rate=44100)
    ok(h, h.run({"file": "a.wav"}))
    got_channels, rate, _, _ = probe(h.cwd / "a.clean.wav")
    assert (got_channels, rate) == (channels, 48000)


@pytest.mark.parametrize(("ext", "codec"), [(".flac", "flac"), (".mp3", "mp3"), (".m4a", "aac"), (".ogg", None)])
def test_each_container_gets_its_codec(host, ext, codec):
    if ext == ".ogg":
        codec = next((c for c in ("opus", "vorbis") if f"lib{c}" in encoders()), None)
        if codec is None:
            pytest.skip("no ogg encoder in this ffmpeg")
    if ext == ".mp3" and "libmp3lame" not in encoders():
        pytest.skip("no mp3 encoder in this ffmpeg")
    h = host()
    make_audio(h.inn / f"a{ext}", rate=48000)
    ok(h, h.run({"file": f"a{ext}"}))
    assert probe(h.cwd / f"a.clean{ext}")[2] == codec


def test_a_file_without_audio_is_refused(host):
    h = host()
    make_video(h.inn / "v.mp4", with_audio=False)
    (h.inn / "v.m4a").write_bytes((h.inn / "v.mp4").read_bytes())  # an audio name, so the extension check passes
    h.run({"file": "v.m4a"})
    assert "no audio stream" in h.said()
    assert h.files() == []


def test_mp4_keeps_its_video_packets_and_gets_clean_aac(host):
    h = host()
    make_video(h.inn / "v.mp4")
    ok(h, h.run({"file": "v.mp4"}))
    assert h.files() == ["v.clean.mp4"] and h.leftovers() == []
    assert video_packets(h.cwd / "v.clean.mp4") == video_packets(h.inn / "v.mp4")
    assert probe(h.cwd / "v.clean.mp4")[1:3] == (48000, "aac")
    assert len(h.server.bodies) == 1


def test_mkv_keeps_its_subtitle(host):
    h = host()
    make_video(h.inn / "v.mkv", subtitle=True)
    ok(h, h.run({"file": "v.mkv"}))
    assert streams(h.cwd / "v.clean.mkv") == [("video", "h264"), ("audio", "aac"), ("subtitle", "subrip")]


def test_webm_gets_opus_audio(host):
    h = host()
    make_video(h.inn / "v.webm")
    ok(h, h.run({"file": "v.webm"}))
    assert streams(h.cwd / "v.clean.webm") == [("video", "vp8"), ("audio", "opus")]


def test_only_the_first_audio_track_is_cleaned_and_the_rest_dropped_with_a_warning(host):
    h = host()
    make_video(h.inn / "v.mp4", audio_tracks=2)
    ok(h, h.run({"file": "v.mp4"}))
    assert [t for t, _ in streams(h.cwd / "v.clean.mp4")].count("audio") == 1
    assert any("dropped" in m for m in h.logs("warn"))


def test_a_video_without_audio_is_refused(host):
    h = host()
    make_video(h.inn / "v.mp4", with_audio=False)
    h.run({"file": "v.mp4"})
    assert "no audio stream" in h.said()
    assert h.files() == []


def test_a_server_failure_on_a_video_leaves_no_output_part_or_temp_file(host):
    h = host(fail_from=1)
    make_video(h.inn / "v.mp4")
    h.run({"file": "v.mp4"})
    assert "engine broke" in h.said()
    assert [p.name for p in h.cwd.iterdir()] == [] and h.leftovers() == []


def test_an_unsupported_extension_is_refused(host):
    h = host()
    (h.inn / "a.txt").write_text("x")
    h.run({"file": "a.txt"})
    assert ".wav" in h.said() and ".webm" in h.said()


def test_a_file_longer_than_two_hours_is_refused_before_any_work(host):
    h = host()
    ff("-f", "lavfi", "-i", "anullsrc=r=1000:cl=mono", "-t", "7300", "-c:a", "pcm_u8", str(h.inn / "long.wav"))
    h.run({"file": "long.wav"})
    assert "longer" in h.said()
    assert h.server.bodies == [] and h.files() == []


def test_a_long_file_goes_to_the_server_in_chunks_of_at_most_a_minute(host):
    h = host()
    make_audio(h.inn / "a.wav", seconds=62, rate=48000)
    ok(h, h.run({"file": "a.wav", "no_normalize": True}))
    assert len(h.server.bodies) == 2
    assert all((len(b) - 44) / 4 / 48000 <= 60 for b in h.server.bodies)
    assert probe(h.cwd / "a.clean.wav")[3] == pytest.approx(62, abs=0.05)


def test_a_server_failure_halfway_leaves_no_output_part_or_temp_file(host):
    h = host(fail_from=2)
    make_audio(h.inn / "a.wav", seconds=62, rate=48000)
    h.run({"file": "a.wav"})
    assert "engine broke" in h.said()
    assert [p.name for p in h.cwd.iterdir()] == []  # hidden .part files included
    assert h.leftovers() == []


def test_an_unreachable_server_names_the_variable(host):
    h = host(url="http://127.0.0.1:9")
    make_audio(h.inn / "a.wav")
    h.run({"file": "a.wav"})
    assert "DOCK_DENOISE_URL" in h.said()
    assert [p.name for p in h.cwd.iterdir()] == [] and h.leftovers() == []


def test_a_name_with_filter_syntax_works(host):
    h = host()
    name = "x';amix.wav"
    make_audio(h.inn / name)
    ok(h, h.run({"file": name}))
    assert h.files() == ["x';amix.clean.wav"]


def test_wav_output_is_24_bit(host):
    h = host()
    make_audio(h.inn / "a.wav")
    ok(h, h.run({"file": "a.wav"}))
    assert probe(h.cwd / "a.clean.wav")[2] == "pcm_s24le"


def test_no_normalize_limits_the_peak_below_full_scale(host):
    h = host()
    make_audio(h.inn / "a.wav", volume=7.9)
    ok(h, h.run({"file": "a.wav", "no_normalize": True}))
    r = subprocess.run(["ffmpeg", "-nostdin", "-i", str(h.cwd / "a.clean.wav"), "-af", "volumedetect", "-f", "null", "-"],
                       capture_output=True, text=True)
    peak = float(r.stderr.split("max_volume:")[1].split("dB")[0])
    assert peak <= -1.0


def test_a_video_named_as_audio_is_refused(host):
    h = host()
    make_video(h.inn / "v.mp4")
    (h.inn / "v.m4a").write_bytes((h.inn / "v.mp4").read_bytes())
    h.run({"file": "v.m4a"})
    assert "video" in h.said()
    assert h.files() == []


@pytest.mark.parametrize("offset", [1.5, 0.05])
def test_audio_that_starts_late_stays_in_sync_with_the_video(host, offset):
    h = host()
    make_video(h.inn / "v.mp4", audio_offset=offset, seconds=5)
    src = h.inn / "v.mp4"
    want = stream_start(src, "a") - stream_start(src, "v")
    assert want == pytest.approx(offset, abs=0.1)
    ok(h, h.run({"file": "v.mp4"}))
    out = h.cwd / "v.clean.mp4"
    assert stream_start(out, "a") - stream_start(out, "v") == pytest.approx(want, abs=0.02)


def test_mkv_keeps_its_attached_font(host, tmp_path):
    font = tmp_path / "f.ttf"
    font.write_bytes(b"\0\1\0\0" + bytes(64))
    h = host()
    make_video(h.inn / "v.mkv", subtitle=True, extra=["-attach", str(font), "-metadata:s:t:0",
                                                      "mimetype=application/x-truetype-font"])
    assert "attachment" in [t for t, _ in streams(h.inn / "v.mkv")]
    ok(h, h.run({"file": "v.mkv"}))
    assert "attachment" in [t for t, _ in streams(h.cwd / "v.clean.mkv")]


def test_the_cleaned_audio_keeps_its_language_title_and_default_flag(host):
    h = host()
    make_video(h.inn / "v.mkv", extra=["-metadata:s:a:0", "language=fra", "-metadata:s:a:0", "title=Voix"])
    ok(h, h.run({"file": "v.mkv"}))
    tags, disposition = stream_info(h.cwd / "v.clean.mkv", "a:0")
    assert tags.get("language") == "fra" and tags.get("title") == "Voix"
    assert disposition["default"] == 1


def cover(path):
    ff("-f", "lavfi", "-i", "color=c=red:size=16x16:d=1", "-frames:v", "1", str(path))


@pytest.mark.parametrize("with_video", [True, False])
def test_cover_art_survives_with_its_attached_pic_flag(host, tmp_path, with_video):
    png = tmp_path / "c.png"
    cover(png)
    h = host()
    if with_video:
        make_video(h.inn / "v.mp4", more_inputs=["-i", str(png)], extra=["-map", "2:v", "-c:v:1", "png", "-disposition:v:1", "attached_pic"])
    else:
        ff("-f", "lavfi", "-i", "sine=f=440:d=3", "-i", str(png), "-map", "0:a", "-map", "1:v", "-c:a", "aac",
           "-c:v", "png", "-disposition:v:0", "attached_pic", str(h.inn / "v.mp4"))
    ok(h, h.run({"file": "v.mp4"}))
    _, disposition = stream_info(h.cwd / "v.clean.mp4", "v:%d" % (1 if with_video else 0))
    assert disposition["attached_pic"] == 1
    assert streams(h.cwd / "v.clean.mp4").count(("video", "png")) == 1


def test_mov_keeps_video_and_gets_aac(host):
    h = host()
    make_video(h.inn / "v.mov")
    ok(h, h.run({"file": "v.mov"}))
    assert video_packets(h.cwd / "v.clean.mov") == video_packets(h.inn / "v.mov")
    assert probe(h.cwd / "v.clean.mov")[2] == "aac"


def test_chapters_are_kept(host, tmp_path):
    meta = tmp_path / "meta.txt"
    meta.write_text(";FFMETADATA1\n[CHAPTER]\nTIMEBASE=1/1\nSTART=0\nEND=1\ntitle=One\n"
                    "[CHAPTER]\nTIMEBASE=1/1\nSTART=1\nEND=3\ntitle=Two\n")
    h = host()
    make_video(h.inn / "v.mkv", more_inputs=["-i", str(meta)], extra=["-map_chapters", "2"])
    assert chapter_titles(h.inn / "v.mkv") == ["One", "Two"]
    ok(h, h.run({"file": "v.mkv"}))
    assert chapter_titles(h.cwd / "v.clean.mkv") == ["One", "Two"]
