"""The subtitle command driven over stdio against the host's real ffmpeg on tiny generated media."""

import os
import subprocess
import time

import pytest
from conftest import ff, ffprobe, has_encoder, needs_ffmpeg, needs_libass

pytestmark = needs_ffmpeg

needs_webm = pytest.mark.skipif(not (has_encoder("libvpx-vp9") and has_encoder("libopus")), reason="no vp9 or opus encoder")
USAGE = -32602


def files(subtitle):
    return sorted(os.listdir(subtitle.out))


def fake_bin(tmp_path, body):
    d = tmp_path / "bin"
    d.mkdir(exist_ok=True)
    (d / "ffmpeg").write_text("#!/bin/sh\n" + body)
    (d / "ffmpeg").chmod(0o755)
    return {"PATH": f"{d}:{os.environ['PATH']}"}


def own_tmp(tmp_path):
    """TMPDIR for the plugin run: a folder the test can look into."""
    d = tmp_path / "systmp"
    d.mkdir(exist_ok=True)
    return d, {"TMPDIR": str(d)}


@pytest.mark.parametrize("inputs", [{"video": "vid.mp4", "subs": "old.ass"}, {"video": "vid.avi", "subs": "a.srt"},
                                    {"video": "audio.mp4", "subs": "a.srt.txt"}, {"video": "vid.mp4", "subs": "a.srt", "lang": "xx"},
                                    {"video": "vid.mp4", "subs": "a.srt", "lang": "ENG"},
                                    {"video": "vid.mp4", "subs": "a.srt", "burn": True, "output": "x.mkv"}])
def test_ac1_refusals_happen_before_ffmpeg_runs(subtitle, tmp_path, inputs):
    # Bug caught: a wrong extension or --lang reaches ffmpeg, or leaves a file.
    marker = tmp_path / "ran"
    env = fake_bin(tmp_path, f"touch {marker}\nexit 3\n")
    r = subtitle(inputs, env=env)
    assert r.error_code == USAGE and not marker.exists() and files(subtitle) == [], r


@pytest.mark.parametrize(("video", "subs", "codec", "fmt"), [
    ("vid.mp4", "a.srt", "mov_text", "mp4"), ("vid.mov", "a.vtt", "mov_text", "mov"), ("vid.mkv", "a.vtt", "subrip", "matroska"),
    pytest.param("vid.webm", "a.srt", "webvtt", "webm", marks=needs_webm)])
def test_ac3_soft_keeps_the_codecs_and_container_and_adds_one_track(subtitle, video, subs, codec, fmt):
    # Bug caught: a stream is re-encoded or dropped, the container changes, or the track has the wrong codec (srt into webm).
    r = subtitle({"video": video, "subs": subs})
    ext = video.rsplit(".", 1)[1]
    assert r.code == 0 and r.outputs == {"file": f"vid-subs.{ext}"}, r
    before, after = ffprobe(subtitle.media / video), ffprobe(subtitle.out / f"vid-subs.{ext}")
    assert after["video"] == before["video"] and after["audio"] == before["audio"] and after["subs"] == [codec]
    assert fmt in after["format"] and files(subtitle) == [f"vid-subs.{ext}"]


def test_ac4_language_goes_on_the_new_last_track_and_old_tracks_stay_mkv(subtitle):
    # Bug caught: the tag lands on the existing track, or existing subtitles are dropped.
    r = subtitle({"video": "withsub.mkv", "subs": "a.srt", "lang": "en"})
    assert r.code == 0, r
    after = ffprobe(subtitle.out / "withsub-subs.mkv")
    assert after["subs"] == ["subrip", "subrip"] and after["langs"] == ["deu", "eng"]


def test_ac6_default_name_is_free_and_o_never_overwrites(subtitle):
    # Bug caught: a second run replaces the first, or an existing -o name is overwritten.
    assert subtitle({"video": "vid.mp4", "subs": "a.srt"}).outputs == {"file": "vid-subs.mp4"}
    assert subtitle({"video": "vid.mp4", "subs": "a.srt"}).outputs == {"file": "vid-subs-2.mp4"}
    assert subtitle({"video": "vid.mp4", "subs": "a.srt", "output": "mine"}).outputs == {"file": "mine.mp4"}
    before = (subtitle.out / "mine.mp4").read_bytes()
    r = subtitle({"video": "vid.mp4", "subs": "a.vtt", "output": "mine.mp4"})
    assert r.code == 1 and "mine.mp4" in " ".join(r.said("error")), r
    assert (subtitle.out / "mine.mp4").read_bytes() == before
    assert files(subtitle) == ["mine.mp4", "vid-subs-2.mp4", "vid-subs.mp4"]


def test_ac7_audio_only_input_has_no_video_stream(subtitle):
    # Bug caught: an audio-only file is accepted and produces a video-less output.
    r = subtitle({"video": "audio.mp4", "subs": "a.srt"})
    assert r.code == 1 and "audio.mp4 has no video stream" in " ".join(r.said("error")) and files(subtitle) == [], r


def test_ac9_corrupt_video_and_empty_subs_fail_clearly_and_leave_nothing(subtitle):
    # Bug caught: a corrupt input gives a stack trace or leaves a .part or temp dir.
    r = subtitle({"video": "text.mp4", "subs": "a.srt"})
    assert r.code == 1 and "text.mp4" in " ".join(r.said("error")) and files(subtitle) == [], r
    r = subtitle({"video": "vid.mp4", "subs": "empty.srt"})
    assert r.code == 1 and "empty.srt" in " ".join(r.said("error")) and files(subtitle) == [], r
    r = subtitle({"video": "missing.mp4", "subs": "a.srt"})
    assert r.code == 1 and "missing.mp4" in " ".join(r.said("error")) and files(subtitle) == [], r


def test_r9_ffmpeg_failure_is_one_line_ending_with_its_last_error_and_leaves_nothing(subtitle, tmp_path):
    # Bug caught: ffmpeg's error is hidden, or the temp dir or part stays.
    env = fake_bin(tmp_path, "echo 'first' >&2\necho 'Muxing exploded' >&2\nexit 3\n")
    r = subtitle({"video": "vid.mp4", "subs": "a.srt"}, env=env)
    [line] = r.said("error")
    assert line.startswith("subtitle: ") and line.endswith("Muxing exploded") and files(subtitle) == [], r


def test_burn_runs_in_a_private_system_temp_dir_with_a_relative_filter_and_the_protocol_whitelist(subtitle, tmp_path):
    # Bug caught: the temp dir is made in the cwd (a SIGKILL leaves it there), the user's file name reaches the filter
    # graph, or ffmpeg runs without -nostdin or a whitelist.
    rec = tmp_path / "rec"
    tmp, tmp_env = own_tmp(tmp_path)
    env = {**fake_bin(tmp_path, f'pwd -P > {rec}\nfor a in "$@"; do echo "$a" >> {rec}; done\nexit 3\n'), **tmp_env}
    r = subtitle({"video": "vid.mp4", "subs": "a'b:c,[d].srt", "burn": True, "lang": "en"}, env=env)
    cwd, *argv = rec.read_text().splitlines()
    assert os.path.dirname(cwd) == str(tmp.resolve()) and os.path.basename(cwd).startswith("dock-subtitle-")
    graph = argv[argv.index("-vf") + 1]
    assert graph.startswith("subtitles=subs.srt:force_style='") and "a'b" not in " ".join(argv[argv.index("-i") + 2:])
    assert argv[0] == "-nostdin" and argv[argv.index("-protocol_whitelist") + 1].startswith("file")
    assert any("--lang" in m and "ignored" in m for m in r.said("warn")), r
    assert files(subtitle) == [] and os.listdir(tmp) == []


def test_burn_maps_the_first_real_video_stream_by_index_and_the_first_audio_only(subtitle, tmp_path):
    # Bug caught: a cover picture or the wrong stream is burned (0:v:0 picked the cover or first video by position).
    rec = tmp_path / "rec"
    env = fake_bin(tmp_path, f'for a in "$@"; do echo "$a" >> {rec}; done\nexit 3\n')
    subtitle({"video": "audiofirst.mp4", "subs": "a.srt", "burn": True}, env=env)
    argv = rec.read_text().splitlines()
    maps = [argv[i + 1] for i, a in enumerate(argv) if a == "-map"]
    assert maps == ["0:1", "0:a:0?"]


def test_cancel_during_a_burn_stops_ffmpeg_and_removes_the_part_and_temp_dir(subtitle, tmp_path):
    # Bug caught: ffmpeg keeps running after a cancel, or the .part file or the temp dir is left behind.
    tmp, tmp_env = own_tmp(tmp_path)
    s = subtitle.start({"video": "vid.mp4", "subs": "a.srt", "burn": True}, env={**fake_bin(tmp_path, "exec sleep 30\n"), **tmp_env})
    s.wait_for_bar()
    time.sleep(0.3)
    assert any(f.endswith(".part") for f in files(subtitle)) and len(os.listdir(tmp)) == 1
    t = time.monotonic()
    s.send(method="cancel", params={})
    r = s.finish()
    assert time.monotonic() - t < 3
    assert r.error_code == -32800 and files(subtitle) == [] and os.listdir(tmp) == [], r


def test_ac11_oversized_subtitle_file_is_refused_before_ffmpeg(subtitle):
    # Bug caught: a huge subtitle file is read whole and handed to ffmpeg.
    r = subtitle({"video": "vid.mp4", "subs": "big.srt", "burn": True})
    assert r.code == 1 and "big.srt" in " ".join(r.said("error")) and files(subtitle) == [], r


def frame_md5(path, at):
    return subprocess.run(["ffmpeg", "-v", "error", "-ss", at, "-i", str(path), "-frames:v", "1", "-f", "md5", "-"],
                          capture_output=True, text=True, check=True).stdout


@needs_libass
def test_ac5_burn_gives_h264_mp4_without_a_subtitle_stream_and_draws_the_cue(subtitle):
    # Bug caught: the text is not drawn, or a subtitle stream is left in the output.
    r = subtitle({"video": "vid.mkv", "subs": "a.vtt", "burn": True})
    assert r.code == 0 and r.outputs == {"file": "vid-subs.mp4"}, r
    out = subtitle.out / "vid-subs.mp4"
    info = ffprobe(out)
    assert info["video"] == ["h264"] and info["subs"] == [] and info["audio"] == ["aac"] and "mp4" in info["format"]
    assert frame_md5(out, "0.5") != frame_md5(subtitle.media / "vid.mkv", "0.5")
    assert files(subtitle) == ["vid-subs.mp4"]


def test_soft_keeps_attachments_such_as_fonts(subtitle):
    # Bug caught: -map 0 style selection without 0:t? drops an mkv's attached font.
    assert ffprobe(subtitle.media / "attached.mkv")["attachments"] == ["font.ttf"]
    r = subtitle({"video": "attached.mkv", "subs": "a.srt"})
    assert r.code == 0, r
    after = ffprobe(subtitle.out / "attached-subs.mkv")
    assert after["attachments"] == ["font.ttf"] and after["subs"] == ["subrip"]


def test_soft_mp4_with_a_mov_text_track_tags_und_then_eng(subtitle):
    # Bug caught: the language lands on the old mov_text track, or the old track is lost.
    r = subtitle({"video": "withsub.mp4", "subs": "a.srt", "lang": "eng"})
    assert r.code == 0, r
    after = ffprobe(subtitle.out / "withsub-subs.mp4")
    assert after["subs"] == ["mov_text", "mov_text"] and after["langs"] == ["und", "eng"]


@needs_webm
def test_soft_webm_with_a_webvtt_track_keeps_it_and_escapes_srt_text(subtitle):
    # Bug caught: an old webvtt track is dropped, or "&" in SRT text makes the webvtt track invalid.
    (subtitle.media / "amp.srt").write_text("1\n00:00:00,100 --> 00:00:00,900\nTom & Jerry < 2\n")
    r = subtitle({"video": "withsub.webm", "subs": "amp.srt"})
    assert r.code == 0, r
    out = subtitle.out / "withsub-subs.webm"
    assert ffprobe(out)["subs"] == ["webvtt", "webvtt"]
    vtt = subprocess.run(["ffmpeg", "-v", "error", "-i", str(out), "-map", "0:s:1", "-c:s", "copy", "-f", "webvtt", "-"], capture_output=True,
                         text=True, check=True).stdout
    assert "Tom & Jerry < 2" in vtt  # unescaped, ffmpeg drops the text after a bare "<" when it reads the WebVTT


def test_cues_starting_after_the_end_of_the_video_are_refused_before_ffmpeg(subtitle, tmp_path):
    # Bug caught: subtitles past the end make a video-less tail or a confusing ffmpeg failure.
    (subtitle.media / "late.srt").write_text("1\n00:00:00,100 --> 00:00:00,500\nok\n\n2\n00:00:30,000 --> 00:00:31,000\nlate\n")
    marker = tmp_path / "ran"
    r = subtitle({"video": "vid.mp4", "subs": "late.srt"}, env=fake_bin(tmp_path, f"touch {marker}\nexit 3\n"))
    msg = " ".join(r.said("error"))
    assert r.code == 1 and "late.srt" in msg and "00:00:30" in msg and "after the end" in msg, r
    assert not marker.exists() and files(subtitle) == []


@pytest.mark.parametrize(("output", "name", "survivor"), [(None, "vid-subs-2.mp4", "vid-subs.mp4"), ("mine", None, "mine.mp4")])
def test_a_name_taken_while_ffmpeg_runs_renumbers_by_default_and_fails_for_o(subtitle, tmp_path, output, name, survivor):
    # Bug caught: publish replaces a file that appeared meanwhile, or an -o name is silently changed.
    target = subtitle.out / survivor
    env = fake_bin(tmp_path, f'for last; do :; done\necho new > "$last"\necho other > {target}\nexit 0\n')
    r = subtitle({"video": "vid.mp4", "subs": "a.srt", **({"output": output} if output else {})}, env=env)
    assert target.read_text() == "other\n"
    if name:
        assert r.code == 0 and r.outputs == {"file": name} and (subtitle.out / name).read_text() == "new\n", r
    else:
        assert r.code == 1 and "mine.mp4 already exists" in " ".join(r.said("error")), r
    assert files(subtitle) == sorted([survivor, *([name] if name else [])])


def age(path, seconds):
    then = time.time() - seconds
    os.utime(path, (then, then), follow_symlinks=False)


def test_stale_part_files_of_this_plugin_are_swept_and_nothing_else(subtitle):
    # Bug caught: a SIGKILLed run's .part stays forever, or the sweep removes a recent part, an -o part or a stranger's file.
    old = 2 * 86400
    stale = [".vid-subs.mp4.deadbeef.part", ".vid-subs-2.mkv.0123abcd.part"]
    keep = {".vid-subs.mp4.cafebabe.part": 0, ".mine.mp4.deadbeef.part": old, ".other-subs.mp4.nothex12.part": old,
            "notes-subs.mp4.deadbeef.part": old, ".x-subs.mp4.deadbeef.part.bak": old}
    for n in [*stale, *keep]:
        (subtitle.out / n).write_text("x")
        age(subtitle.out / n, keep.get(n, old))
    (subtitle.out / ".link-subs.mp4.deadbeef.part").symlink_to(subtitle.media / "a.srt")
    age(subtitle.out / ".link-subs.mp4.deadbeef.part", old)
    assert subtitle({"video": "vid.mp4", "subs": "a.srt"}).code == 0
    assert set(files(subtitle)) == {*keep, ".link-subs.mp4.deadbeef.part", "vid-subs.mp4"}
    assert (subtitle.media / "a.srt").exists()


def render(subtitle, folder, name, text, out):
    cue = "00:00:00,000 --> 00:00:02,000" if name.endswith("srt") else "00:00.000 --> 00:02.000"
    (folder / name).write_text(("WEBVTT\n\n" if name.endswith("vtt") else "1\n") + f"{cue}\n{text}\n")
    r = subtitle({"video": "blue.mp4", "subs": name, "burn": True, "output": out}, in_dir=folder)
    assert r.code == 0, r
    return subprocess.run(["ffmpeg", "-v", "error", "-ss", "0.5", "-i", str(subtitle.out / f"{out}.mp4"), "-frames:v", "1", "-f", "rawvideo",
                           "-pix_fmt", "gray", "-"], capture_output=True, check=True).stdout


@pytest.fixture
def blue(tmp_path):
    d = tmp_path / "blue"
    d.mkdir()
    ff("-f", "lavfi", "-i", "color=c=blue:s=640x360:d=2:r=25", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(d / "blue.mp4"))
    return d


@needs_libass
def test_burn_draws_white_text_in_the_bottom_band_at_about_five_percent_height(subtitle, blue):
    # Bug caught: text drawn at the top or middle, far too big or tiny (wrong PlayResY scaling), or not drawn at all.
    frame = render(subtitle, blue, "a.srt", "HELLO", "plain")
    width, height = 640, 360
    assert len(frame) == width * height
    background = frame[0]
    rows = [y for y in range(height) if any(abs(frame[y * width + x] - background) > 60 for x in range(width))]
    assert rows, "nothing was drawn"
    assert rows[0] > height * 0.5 and rows[-1] < height
    assert 0.03 <= (rows[-1] - rows[0] + 1) / height <= 0.08, (rows[0], rows[-1])


@needs_libass
@pytest.mark.parametrize(("name", "markup"), [("a.srt", "{\\fs200}{\\pos(-500,-500)}hi"), ("b.srt", '<font size="90" face="X">hi</font>'),
                                              ("c.vtt", "<c.yellow>hi</c>"), ("d.vtt", "<b>h</b>{\\an8}i")])
def test_burn_draws_markup_cues_exactly_like_plain_text(subtitle, blue, name, markup):
    # Bug caught: override tags move or resize the text, or tags are drawn literally.
    plain = name[0] + "_plain" + name[1:]
    assert render(subtitle, blue, name, markup, "marked") == render(subtitle, blue, plain, "hi", "plain")
