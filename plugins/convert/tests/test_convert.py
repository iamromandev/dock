"""The convert command driven over stdio against the host's real ffmpeg."""

import os
import shutil
import time

import pytest
from conftest import ffprobe, has_encoder, needs_ffmpeg

pytestmark = needs_ffmpeg

AUDIO = ["mp3", "m4a", "aac", "wav", "flac", "ogg", "opus"]
VIDEO = ["mp4", "mkv", "webm", "mov", "gif"]


def files(convert):
    return sorted(os.listdir(convert.out))


def test_ac1_mp4_to_mp3_is_audio_only_and_ten_seconds(convert):
    # Bug caught: the video stream is kept, or the whole run is not converted.
    r = convert({"file": "clip.mp4", "to": "mp3"})
    assert r.code == 0 and r.outputs == {"file": "clip.mp3"}, r
    info = ffprobe(convert.out / "clip.mp3")
    assert not info["has_video"] and info["has_audio"] and info["duration"] == pytest.approx(10, abs=0.5)
    assert files(convert) == ["clip.mp3"]
    assert r.said("info")[-1].startswith("wrote clip.mp3 (") and "10" in r.said("info")[-1]


def test_nfr3_ten_second_mp4_to_mp3_takes_under_five_seconds(convert):
    r = convert({"file": "clip.mp4", "to": "mp3"})
    assert r.code == 0 and r.seconds < 5


@pytest.mark.parametrize("to", AUDIO + VIDEO)
def test_ac2_every_target_is_read_back_by_ffprobe(convert, to):
    # Bug caught: a target whose codec/muxer pairing ffmpeg rejects, or a .part name that confuses the muxer.
    if to == "ogg" and not has_encoder("libvorbis"):
        pytest.skip("this ffmpeg has no libvorbis (the Debian ffmpeg in the image does)")
    r = convert({"file": "small.mp4", "to": to})
    assert r.code == 0 and r.outputs == {"file": f"small.{to}"}, r.logs
    info = ffprobe(convert.out / f"small.{to}")
    assert info["duration"] == pytest.approx(3, abs=1.0 if to == "aac" else 0.5)  # raw ADTS has no header duration: an estimate
    assert info["has_video"] == (to in VIDEO) and info["has_audio"] == (to != "gif")
    assert files(convert) == [f"small.{to}"]


def test_target_is_case_insensitive_with_optional_dot(convert):
    assert convert({"file": "small.mp4", "to": ".MP3"}).outputs == {"file": "small.mp3"}


@pytest.mark.parametrize(("inputs", "message", "code"), [
    ({"file": "small.mp4", "to": "xyz"}, "convert: unsupported target 'xyz'; use one of: mp3 m4a aac wav flac ogg opus mp4 mkv webm mov gif", -32602),
    ({"file": "text.mp4", "to": "mp3"}, "convert: text.mp4 is not an audio or video file", None),
    ({"file": "tone.mp3", "to": "mp4"}, "convert: tone.mp3 has no video to convert to mp4", None),
    ({"file": "cover.mp3", "to": "gif"}, "convert: cover.mp3 has no video to convert to gif", None),
    ({"file": "nope.mp4", "to": "mp3"}, "convert: no such file nope.mp4 in ", None),
    ({"file": "small.mp4", "to": "mp3", "size": "480p"}, "--size", -32602),
    ({"file": "small.mp4", "to": "mp3", "start": "2", "end": "1"}, "end", -32602),
    ({"file": "small.mp4", "to": "mp3", "start": "abc"}, "--start must be", -32602),
    ({"file": "small.mp4", "to": "mp3", "start": "00:09"}, "past", None),
    ({"file": "small.mp4", "to": "mp3", "out": "a/b"}, "plain name", None),
    ({"file": "empty.mp4", "to": "mp3"}, "empty.mp4", None),
    ({"file": "truncated.mp4", "to": "mp3"}, "truncated.mp4", None),
])
def test_ac4_rejections_write_nothing(convert, inputs, message, code):
    # Bug caught: a bad request reaches ffmpeg, leaves a file, or gives a message that is not the specified one.
    r = convert(inputs)
    text = " | ".join(r.said("error")) + r.answer.get("error", {}).get("message", "")
    assert message in text, r
    assert (r.error_code == code) if code else (r.code == 1), r
    assert files(convert) == []


@pytest.mark.parametrize(("extra", "low", "high"), [
    ({"start": "2", "end": "5"}, 2.5, 3.5), ({"start": "00:00:07"}, 2.5, 3.5), ({"end": "4.5"}, 4.0, 5.0),
    ({"start": "8", "end": "99"}, 1.5, 2.5),
])
def test_ac5_trim_durations(convert, extra, low, high):
    # Bug caught: -ss after -i, -t taken as an end time, or an end past the duration not clamped.
    r = convert({"file": "clip.mp4", "to": "mp4", **extra})
    assert r.code == 0, r.logs
    assert low <= ffprobe(convert.out / "clip.mp4")["duration"] <= high


@pytest.mark.parametrize(("file", "size", "height"), [("clip.mp4", "480p", 480), ("clip.mp4", "720p", 720), ("small.mp4", "1080p", 480)])
def test_ac6_heights_never_scale_up(convert, file, size, height):
    r = convert({"file": file, "to": "mp4", "size": size, "end": "1"})
    assert r.code == 0, r.logs
    assert ffprobe(convert.out / file)["height"] == height


def test_ac8_naming(convert):
    # Bug caught: an existing output replaced, -o ignored, or the input overwritten when in and out are one folder.
    assert convert({"file": "small.mp4", "to": "mp3"}).outputs == {"file": "small.mp3"}
    assert convert({"file": "small.mp4", "to": "mp3"}).outputs == {"file": "small-1.mp3"}
    assert convert({"file": "small.mp4", "to": "mp3"}).outputs == {"file": "small-2.mp3"}
    assert convert({"file": "small.mp4", "to": "mp3", "out": "song"}).outputs == {"file": "song.mp3"}
    assert convert({"file": "my clip é ü.mp4", "to": "mp3"}).outputs == {"file": "my clip é ü.mp3"}
    same = convert.out / "a.mp3"
    shutil.copy(convert.media / "tone.mp3", same)
    before = same.read_bytes()
    r = convert({"file": "a.mp3", "to": "mp3", "end": "2"}, in_dir=convert.out)
    assert r.outputs == {"file": "a-1.mp3"} and same.read_bytes() == before


def test_ac9_progress_has_at_least_two_updates_and_ends_at_100(convert):
    r = convert({"file": "clip.mp4", "to": "webm"})
    assert r.code == 0 and len(r.bars) >= 2
    percents = [b["percent"] for b in r.bars if b.get("percent") is not None]
    assert percents == sorted(percents) and percents[-1] == 100 and all(0 <= p <= 100 for p in percents)


def test_ac10_cancel_gives_32800_within_two_seconds_and_removes_the_partial(convert):
    # Bug caught: ffmpeg keeps running after a cancel, or its .part file is left behind.
    s = convert.start({"file": "clip.mp4", "to": "webm"})
    s.wait_for_bar()
    time.sleep(0.5)
    assert any(f.endswith(".part") for f in files(convert))
    t = time.monotonic()
    s.send(method="cancel", params={})
    r = s.finish()
    assert time.monotonic() - t < 2
    assert r.error_code == -32800 and files(convert) == []


def test_ac11_ffmpeg_failure_names_the_error_and_leaves_nothing(convert, tmp_path):
    # Bug caught: a failed encode leaves a .part or a half-named output, or hides ffmpeg's last stderr line.
    fake = tmp_path / "bin"
    fake.mkdir()
    (fake / "ffmpeg").write_text("#!/bin/sh\necho 'Conversion exploded' >&2\nexit 3\n")
    (fake / "ffmpeg").chmod(0o755)
    r = convert({"file": "small.mp4", "to": "mp3"}, env={"PATH": f"{fake}:{os.environ['PATH']}"})
    assert r.code == 1 and "convert: ffmpeg failed: Conversion exploded" in r.said("error"), r
    assert files(convert) == []


@pytest.mark.parametrize("name", ["url.m3u8", "local.m3u8", "concat.ffconcat"])
def test_ac11_playlists_are_refused(convert, name):
    # Bug caught: a playlist reaches the network or reads another file through ffmpeg.
    r = convert({"file": name, "to": "mp3"})
    assert r.code == 1 and files(convert) == [], r


def test_ac11_input_over_the_byte_limit_is_refused(convert):
    r = convert({"file": "clip.mp4", "to": "mp3"}, env={"DOCK_CONVERT_MAX_BYTES": "1000"})
    assert r.code == 1 and "DOCK_CONVERT_MAX_BYTES" in " ".join(r.said("error")) and files(convert) == []


def test_ac11_run_over_the_time_limit_is_stopped_and_names_the_limit(convert):
    r = convert({"file": "clip.mp4", "to": "webm"}, env={"DOCK_CONVERT_MAX_SECONDS": "1"})
    assert r.code == 1 and "DOCK_CONVERT_MAX_SECONDS" in " ".join(r.said("error")), r
    assert r.seconds < 6 and files(convert) == []


def test_lossless_quality_is_noted(convert):
    r = convert({"file": "small.mp4", "to": "wav", "quality": "high"})
    assert r.code == 0 and any("ignored" in m for m in r.said()), r


PLAIN_FFMPEG = shutil.which("ffmpeg")


def fake_bin(tmp_path, name, body):
    d = tmp_path / "bin"
    d.mkdir(exist_ok=True)
    (d / name).write_text("#!/bin/sh\n" + body)
    (d / name).chmod(0o755)
    return {"PATH": f"{d}:{os.environ['PATH']}"}


def test_file_created_at_the_final_name_during_the_encode_survives(convert, tmp_path):
    # Bug caught: os.replace overwrites a file that appeared while ffmpeg ran.
    env = fake_bin(tmp_path, "ffmpeg", f'echo precious > "$PWD/small.mp3"\nexec {PLAIN_FFMPEG} "$@"\n')
    r = convert({"file": "small.mp4", "to": "mp3"}, env=env)
    assert r.outputs == {"file": "small-1.mp3"}, r
    assert (convert.out / "small.mp3").read_text() == "precious\n"
    assert files(convert) == ["small-1.mp3", "small.mp3"]


def test_part_like_symlink_is_never_written_through(convert, tmp_path):
    # Bug caught: a fixed, predictable .part name lets a planted symlink redirect ffmpeg's output.
    victim = tmp_path / "victim"
    victim.write_text("keep")
    (convert.out / ".small.mp3.part").symlink_to(victim)
    r = convert({"file": "small.mp4", "to": "mp3"})
    assert r.outputs == {"file": "small.mp3"}, r
    assert victim.read_text() == "keep"


def test_two_concurrent_converts_of_the_same_stem_give_two_files(convert):
    # Bug caught: both runs share one .part or the second replaces the first output.
    a = convert.start({"file": "small.mp4", "to": "mp3"})
    b = convert.start({"file": "small.mp4", "to": "mp3"})
    ra, rb = a.finish(), b.finish()
    assert sorted([ra.outputs["file"], rb.outputs["file"]]) == ["small-1.mp3", "small.mp3"], (ra, rb)
    assert files(convert) == ["small-1.mp3", "small.mp3"]


@pytest.mark.parametrize("to", ["mp4", "mkv", "mov", "webm"])
def test_odd_sized_video_is_converted_with_even_sides(convert, to):
    # Bug caught: libx264/vp9 refuse a 641x481 input.
    r = convert({"file": "odd.mkv", "to": to})
    assert r.code == 0 and r.outputs == {"file": f"odd.{to}"}, r.logs
    info = ffprobe(convert.out / f"odd.{to}")
    assert info["height"] % 2 == 0 and info["width"] % 2 == 0


def test_six_channel_input_to_mp3_is_stereo(convert):
    # Bug caught: libmp3lame fails on more than 2 channels.
    r = convert({"file": "six.wav", "to": "mp3"})
    assert r.code == 0, r.logs
    assert ffprobe(convert.out / "six.mp3")["channels"] == 2


def test_ffmpeg_failure_always_reports_its_last_line(convert, tmp_path):
    # Bug caught: the stderr tail is read before the reader thread has it.
    env = fake_bin(tmp_path, "ffmpeg", "echo first >&2\necho 'Conversion exploded' >&2\nexit 3\n")
    for _ in range(5):
        r = convert({"file": "small.mp4", "to": "mp3"}, env=env)
        assert "convert: ffmpeg failed: Conversion exploded" in r.said("error"), r


def test_percent_in_the_input_name_is_refused(convert):
    # Bug caught: x%03d.jpg is expanded by ffmpeg's image2 demuxer into many files.
    r = convert({"file": "x%03d.jpg", "to": "gif"})
    assert r.code == 1 and "%" in " ".join(r.said("error")) and files(convert) == [], r


def test_cancel_during_ffprobe_is_prompt(convert, tmp_path):
    # Bug caught: a hung ffprobe keeps the cancel waiting.
    env = fake_bin(tmp_path, "ffprobe", "exec sleep 30\n")
    s = convert.start({"file": "small.mp4", "to": "mp3"}, env=env)
    time.sleep(0.7)
    t = time.monotonic()
    s.send(method="cancel", params={})
    r = s.finish()
    assert time.monotonic() - t < 2
    assert r.error_code == -32800 and files(convert) == [], r


def test_symlinked_input_names_the_output_after_the_given_name(convert):
    # Bug caught: the stem comes from the realpath, so a.mp4 -> b.mp4 gives b.mp3.
    (convert.media / "link-a.mp4").symlink_to(convert.media / "small.mp4")
    try:
        assert convert({"file": "link-a.mp4", "to": "mp3"}).outputs == {"file": "link-a.mp3"}
    finally:
        (convert.media / "link-a.mp4").unlink()


def test_gif_quality_is_noted_over_stdio(convert):
    r = convert({"file": "small.mp4", "to": "gif", "quality": "high", "end": "1"})
    assert r.code == 0 and any("--quality" in m for m in r.said("warn")), r
