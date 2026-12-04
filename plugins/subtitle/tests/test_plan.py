"""src/media/plan.py: the exact ffmpeg argv and the checks on names and --lang."""

import pytest
from media import plan
from plugkit.cancel import Failure

HEAD = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-protocol_whitelist", "file,pipe"]
TAIL = ["-progress", "pipe:1", "-nostats", "-y", "/o/.x.part"]
STYLE = ("subtitles=subs.{kind}:force_style='FontName=DejaVu Sans,FontSize=14,PrimaryColour=&H00FFFFFF,"
         "OutlineColour=&H00000000,BorderStyle=1,Outline=2,Alignment=2,MarginV=12'")


def soft_argv(container, count, lang, codec, muxer):
    base = HEAD + ["-i", "/i/v.x", "-i", "/t/subs.srt", "-map", "0:v?", "-map", "0:a?", "-map", "0:s?", "-map", "0:t?", "-map", "1:0",
                   "-c", "copy", f"-c:s:{count}", codec]
    if lang:
        base += [f"-metadata:s:s:{count}", f"language={lang}"]
    return base + ["-f", muxer] + TAIL


@pytest.mark.parametrize(("container", "codec", "muxer"), [("mp4", "mov_text", "mp4"), ("mov", "mov_text", "mov"),
                                                           ("mkv", "srt", "matroska"), ("webm", "webvtt", "webm")])
def test_soft_argv_per_container_keeps_everything_and_adds_the_track_last(container, codec, muxer):
    # Bug caught: a wrong codec for a container, or the new track mapped before the existing ones.
    argv = plan.soft("/i/v.x", "/t/subs.srt", container, 0, None, "/o/.x.part")
    assert argv == soft_argv(container, 0, None, codec, muxer)


def test_soft_argv_maps_attachments_but_no_data_streams():
    # Bug caught: fonts attached to an mkv are dropped, or data streams are mapped into the output.
    argv = plan.soft("/i/v.x", "/t/subs.srt", "mkv", 0, None, "/o/.x.part")
    assert "0:t?" in argv and "0:d?" not in argv


def test_soft_argv_indexes_the_language_after_existing_subtitle_tracks():
    # Bug caught: the language lands on the first existing track instead of the new one.
    argv = plan.soft("/i/v.x", "/t/subs.srt", "mkv", 2, "fra", "/o/.x.part")
    assert argv == soft_argv("mkv", 2, "fra", "srt", "matroska")


def test_burn_argv_copies_ok_audio_and_filters_by_a_relative_name():
    # Bug caught: the filter holds a path, or the style or x264 settings drift.
    argv = plan.burn("/i/v.mkv", "srt", "aac", "/o/.x.part", 2)
    assert argv == HEAD + ["-i", "/i/v.mkv", "-map", "0:2", "-map", "0:a:0?", "-vf", STYLE.format(kind="srt"),
                           "-c:v", "libx264", "-crf", "20", "-preset", "veryfast", "-pix_fmt", "yuv420p",
                           "-c:a", "copy", "-sn", "-f", "mp4"] + TAIL


@pytest.mark.parametrize(("codec", "audio"), [("mp3", ["-c:a", "copy"]), ("alac", ["-c:a", "copy"]), ("opus", ["-c:a", "copy"]),
                                              ("flac", ["-c:a", "aac"]), ("vorbis", ["-c:a", "aac"])])
def test_burn_audio_is_copied_only_for_the_four_codecs(codec, audio):
    # Bug caught: an audio codec mp4 cannot hold (flac, vorbis) is copied and the mux fails.
    argv = plan.burn("/i/v.webm", "vtt", codec, "/o/.x.part", 0)
    assert argv[argv.index("-c:a"):argv.index("-c:a") + 2] == audio


def test_burn_without_audio_maps_and_encodes_none():
    # Bug caught: audio options are given for a silent video.
    argv = plan.burn("/i/v.mp4", "srt", "", "/o/.x.part", 0)
    assert "-c:a" not in argv and "0:a:0?" not in argv


@pytest.mark.parametrize("name", [None, "out", "out.mp4", "OUT.MP4"])
def test_burn_name_accepts_mp4_or_no_extension(name):
    plan.check_burn_name(name)


@pytest.mark.parametrize("name", ["out.mkv", "out.webm", "out.mov", "out.srt"])
def test_burn_name_refuses_other_extensions_with_the_fix(name):
    # Bug caught: -o x.mkv --burn writes an mp4 into a file named .mkv.
    with pytest.raises(Failure, match=r"--burn writes \.mp4; use -o name\.mp4") as e:
        plan.check_burn_name(name)
    assert e.value.code == plan.USAGE


@pytest.mark.parametrize(("video", "subs", "want"), [("a.MP4", "b.SRT", ("mp4", "srt")), ("a.mkv", "b.vtt", ("mkv", "vtt")),
                                                     ("a.webm", "b.srt", ("webm", "srt")), ("a.mov", "b.srt", ("mov", "srt"))])
def test_check_names_accepts_the_listed_extensions(video, subs, want):
    assert plan.check_names(video, subs) == want


@pytest.mark.parametrize(("video", "subs"), [("a.avi", "b.srt"), ("a.mp4", "b.ass"), ("a.mp3", "b.srt"), ("a", "b.srt"), ("a.mp4", "b.srt.txt")])
def test_check_names_refuses_other_extensions(video, subs):
    # Bug caught: an unsupported file reaches ffmpeg.
    with pytest.raises(Failure) as e:
        plan.check_names(video, subs)
    assert e.value.args[0].startswith("subtitle: ") and e.value.code == plan.USAGE


@pytest.mark.parametrize(("text", "want"), [("en", "eng"), ("de", "deu"), ("pt", "por"), ("eng", "eng"), ("haw", "haw")])
def test_language_maps_two_letter_codes_and_passes_three_letter_ones(text, want):
    assert plan.language(text) == want


@pytest.mark.parametrize("text", ["xx", "EN", "e", "abcd", "e1", "en-US", ""])
def test_language_refuses_unknown_or_malformed_codes(text):
    # Bug caught: a tag ffmpeg writes as junk is accepted.
    with pytest.raises(Failure):
        plan.language(text)
