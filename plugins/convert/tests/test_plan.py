"""plan.build: pure argv for every target, errors, trimming, scaling and quality."""

import re

import pytest

from media.plan import TARGETS, USAGE, Request, build, check, notes
from media.probe import Info
from plugkit.cancel import Failure

SRC, DST = "/in/USERTEXT in.mp4", "/out/.USERTEXT out.mp3.part"
VIDEO = Info(duration=10.0, has_audio=True, has_video=True, height=1080, cover_only=False)
AUDIO = Info(duration=10.0, has_audio=True, has_video=False, height=None, cover_only=False)
COVER = Info(duration=10.0, has_audio=True, has_video=False, height=500, cover_only=True)
SILENT = Info(duration=10.0, has_audio=False, has_video=True, height=1080, cover_only=False)


def argv_of(to, info=VIDEO, **kw):
    return build(Request(to=to, **kw), info, SRC, DST)[0]


def after(argv, flag):
    return argv[argv.index(flag) + 1]


def has_seq(argv, *seq):
    return any(argv[i:i + len(seq)] == list(seq) for i in range(len(argv)))


AUDIO_TARGETS = ["mp3", "m4a", "aac", "wav", "flac", "ogg", "opus"]
VIDEO_TARGETS = ["mp4", "mkv", "webm", "mov"]


def test_targets_table():
    assert set(TARGETS) == set(AUDIO_TARGETS + VIDEO_TARGETS + ["gif"])


@pytest.mark.parametrize(("to", "codec", "extra"), [
    ("mp3", "libmp3lame", ["-b:a", "192k"]), ("m4a", "aac", ["-b:a", "160k"]), ("aac", "aac", ["-b:a", "160k"]),
    ("wav", "pcm_s16le", []), ("flac", "flac", []), ("ogg", "libvorbis", ["-q:a", "5"]), ("opus", "libopus", ["-b:a", "96k"]),
])
def test_audio_targets_write_audio_only_from_the_first_audio_stream(to, codec, extra):
    # Bug caught: a video input leaks its video stream into an audio file, or the wrong codec/default quality is used.
    argv = argv_of(to)
    assert "-vn" in argv and has_seq(argv, "-map", "0:a:0") and "0:v:0" not in argv
    assert has_seq(argv, "-c:a", codec, *extra)


@pytest.mark.parametrize("to", VIDEO_TARGETS)
def test_video_targets_map_first_video_and_audio(to):
    argv = argv_of(to)
    assert has_seq(argv, "-map", "0:v:0") and has_seq(argv, "-map", "0:a:0?")


@pytest.mark.parametrize(("to", "vcodec", "acodec"), [("mp4", "libx264", "aac"), ("mov", "libx264", "aac"), ("mkv", "libx264", "aac"), ("webm", "libvpx-vp9", "libopus")])
def test_video_codecs(to, vcodec, acodec):
    argv = argv_of(to)
    assert after(argv, "-c:v") == vcodec and after(argv, "-c:a") == acodec


def test_x264_options_and_faststart():
    mp4, mkv = argv_of("mp4"), argv_of("mkv")
    assert has_seq(mp4, "-crf", "23", "-preset", "medium", "-pix_fmt", "yuv420p") and has_seq(mp4, "-b:a", "160k")
    assert has_seq(mp4, "-movflags", "+faststart") and has_seq(argv_of("mov"), "-movflags", "+faststart")
    assert "-movflags" not in mkv


def test_webm_uses_crf_with_zero_bitrate():
    assert has_seq(argv_of("webm"), "-crf", "32", "-b:v", "0")


@pytest.mark.parametrize(("to", "flag", "values"), [
    ("mp3", "-b:a", ["128k", "192k", "256k"]), ("m4a", "-b:a", ["96k", "160k", "256k"]), ("ogg", "-q:a", ["3", "5", "7"]),
    ("opus", "-b:a", ["64k", "96k", "160k"]), ("mp4", "-crf", ["28", "23", "19"]), ("webm", "-crf", ["38", "32", "28"]),
])
def test_quality_presets_differ_and_medium_is_the_default(to, flag, values):
    # Bug caught: low/high swapped, or the default is not medium.
    got = [after(argv_of(to, quality=q), flag) for q in ("low", "medium", "high")]
    assert got == values
    assert after(argv_of(to), flag) == values[1]


@pytest.mark.parametrize("to", ["wav", "flac"])
def test_lossless_targets_ignore_quality_with_a_note(to):
    # Bug caught: a bitrate passed to a lossless encoder, or the user not told quality was ignored.
    argv = argv_of(to, quality="low")
    assert "-b:a" not in argv and "-q:a" not in argv
    assert any("ignored" in n for n in notes(Request(to=to, quality="low"), 10.0))
    assert notes(Request(to=to), 10.0) == []


def test_gif_filter_graph_is_one_filter_complex_without_audio():
    argv = argv_of("gif")
    assert after(argv, "-filter_complex") == "[0:v:0]fps=15,scale=trunc(iw/2)*2:trunc(ih/2)*2,split[a][b];[a]palettegen[p];[b][p]paletteuse[out]"
    assert has_seq(argv, "-map", "[out]") and "-an" in argv and "-vf" not in argv and argv.count("-filter_complex") == 1


def test_gif_with_size_scales_before_the_palette():
    graph = after(argv_of("gif", size=480), "-filter_complex")
    assert graph.startswith("[0:v:0]fps=15,scale=-2:'trunc(min(ih,480)/2)*2',split[a][b];")


def test_gif_longer_than_a_minute_warns():
    req = Request(to="gif")
    long = Info(duration=90.0, has_audio=False, has_video=True, height=720, cover_only=False)
    expected = build(req, long, SRC, DST)[1]
    assert any("60" in n for n in notes(req, expected))
    assert not any("60" in n for n in notes(req, 59.0))


@pytest.mark.parametrize("to", ["mp4", "webm"])
def test_size_scales_down_only_with_even_width(to):
    # Bug caught: scale=-1 (odd widths break yuv420p) or a plain height that upscales small inputs.
    assert after(argv_of(to, size=720), "-vf") == "scale=-2:'trunc(min(ih,720)/2)*2'"


@pytest.mark.parametrize("to", ["mp4", "mkv", "mov", "webm"])
def test_dimensions_are_always_evened_out(to):
    # Bug caught: an odd-sized input reaches libx264/vp9 (yuv420p needs even sides) when no --size is given.
    assert after(argv_of(to), "-vf") == "scale=trunc(iw/2)*2:trunc(ih/2)*2"


@pytest.mark.parametrize(("kw", "match"), [(dict(end=0.0), "after"), (dict(start=5.0, end=5.0004), "too short")])
def test_empty_or_tiny_spans_are_usage_errors(kw, match):
    # Bug caught: --end 0 alone, or a span that rounds to -t 0, reaches ffmpeg.
    with pytest.raises(Failure, match=match) as e:
        build(Request(to="mp3", **kw), VIDEO, SRC, DST)
    assert e.value.code == USAGE


def test_multichannel_audio_is_mixed_down_for_mp3_and_aac_family():
    six = Info(duration=10.0, has_audio=True, has_video=False, height=None, cover_only=False, channels=6)
    two = Info(duration=10.0, has_audio=True, has_video=False, height=None, cover_only=False, channels=2)
    for to in ("mp3", "m4a", "aac"):
        assert has_seq(build(Request(to=to), six, SRC, DST)[0], "-ac", "2")
    assert has_seq(build(Request(to="mp3"), two, SRC, DST)[0], "-ac", "2")
    assert "-ac" not in build(Request(to="m4a"), two, SRC, DST)[0]
    assert "-ac" not in build(Request(to="flac"), six, SRC, DST)[0]


def test_vp9_uses_row_mt_and_good_deadline():
    assert has_seq(argv_of("webm"), "-row-mt", "1", "-deadline", "good", "-cpu-used", "2")


def test_gif_quality_is_noted():
    assert any("--quality" in n for n in notes(Request(to="gif", quality="low"), 5.0))


def test_trim_puts_ss_before_input_and_t_is_the_span():
    # Bug caught: -ss after -i (slow, inexact) or -t given as the end time.
    argv, expected = build(Request(to="mp3", start=2.0, end=5.5), VIDEO, SRC, DST)
    assert argv.index("-ss") < argv.index("-i") < argv.index("-t")
    assert after(argv, "-ss") == "2" and after(argv, "-t") == "3.5" and expected == pytest.approx(3.5)


def test_end_past_duration_is_clamped_and_start_alone_goes_to_the_end():
    argv, expected = build(Request(to="mp3", start=4.0, end=99.0), VIDEO, SRC, DST)
    assert "-t" not in argv and expected == pytest.approx(6.0)
    assert build(Request(to="mp3", start=4.0), VIDEO, SRC, DST)[1] == pytest.approx(6.0)


def test_progress_is_machine_readable_and_output_is_a_part_with_explicit_format():
    argv = argv_of("mp3")
    assert has_seq(argv, "-progress", "pipe:1", "-nostats") and argv[-1] == DST
    assert after(argv, "-f") == "mp3"  # the .part name tells ffmpeg nothing
    assert argv[0] == "ffmpeg" and has_seq(argv, "-nostdin") and has_seq(argv, "-protocol_whitelist", "file,pipe")


def test_argv_holds_user_text_only_in_the_two_paths():
    # Bug caught: a name or option is interpolated into a filter or codec argument.
    for to in AUDIO_TARGETS + VIDEO_TARGETS + ["gif"]:
        argv = argv_of(to, size=480 if to in VIDEO_TARGETS + ["gif"] else None, start=1.0, end=3.0)
        hits = [a for a in argv if "USERTEXT" in a]
        assert hits == [SRC, DST]
        assert argv[argv.index("-i") + 1] == SRC
        assert not [a for a in argv if a not in hits and re.search(r"[;`$|&<>]", a.replace("[a][b];", "").replace("[p];", "").replace("paletteuse[out]", ""))]


@pytest.mark.parametrize(("info", "to"), [(AUDIO, "mp4"), (AUDIO, "gif"), (COVER, "webm"), (COVER, "mov")])
def test_video_target_without_video_is_refused(info, to):
    # Bug caught: cover art counted as video.
    with pytest.raises(Failure, match=f"has no video to convert to {to}"):
        build(Request(to=to), info, SRC, DST)


def test_cover_art_only_input_is_fine_for_audio_targets():
    assert has_seq(build(Request(to="mp3"), COVER, SRC, DST)[0], "-map", "0:a:0")


def test_audio_target_without_audio_is_refused():
    with pytest.raises(Failure, match="no audio"):
        build(Request(to="mp3"), SILENT, SRC, DST)


def test_silent_video_converts_without_audio_options():
    argv = build(Request(to="mp4"), SILENT, SRC, DST)[0]
    assert "-c:a" not in argv and "0:a:0?" not in argv


@pytest.mark.parametrize("kw", [dict(start=5.0, end=5.0), dict(start=5.0, end=2.0), dict(size=720), dict(start=10.0), dict(start=11.0)])
def test_bad_ranges_and_audio_size_are_errors(kw):
    # Bug caught: a zero or negative span, a start past the end, or --size on an audio file reaches ffmpeg.
    with pytest.raises(Failure):
        build(Request(to="mp3", **kw), VIDEO, SRC, DST)


def test_check_rejects_size_for_audio_targets_before_any_probe():
    with pytest.raises(Failure, match="--size"):
        check(Request(to="wav", size=480))
