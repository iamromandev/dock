"""audio.mix with the real ffmpeg: the dubbed clips over the original audio turned down by 15 dB."""

import json
import re
from array import array
import subprocess

import pytest

from audio import mix
from media.encode import encode
from media.probe import probe
from plugkit import cancel


def ff(*args):
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", *args], check=True, stdin=subprocess.DEVNULL)


def make_video(path, codec="libx264", seconds=3):
    ff("-f", "lavfi", "-i", f"testsrc=size=64x64:rate=10:duration={seconds}",
       "-f", "lavfi", "-i", f"sine=frequency=1000:duration={seconds}", "-c:v", codec, "-c:a",
       "libopus" if str(path).endswith("webm") else "aac", str(path))


def make_clip(path, seconds=0.5):
    ff("-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}:sample_rate=24000", "-ac", "1", str(path))


def rms(path, start, length, bandpass=False):
    """The RMS level in dB of `length` seconds of a file from `start`, of its 1 kHz part if `bandpass`."""
    af = ("bandpass=f=1000:width_type=h:w=100," if bandpass else "") + "astats=metadata=0"
    err = subprocess.run(["ffmpeg", "-nostdin", "-ss", str(start), "-t", str(length), "-i", str(path), "-vn", "-af", af,
                          "-f", "null", "-"], capture_output=True, text=True).stderr
    return float(re.findall(r"RMS level dB: (-?[\d.]+)", err)[-1])


def streams(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(path)], capture_output=True,
                         text=True, check=True).stdout
    return {s["codec_type"]: s["codec_name"] for s in json.loads(out)["streams"]}


def run_mix(tmp_path, video, container="mp4"):
    clips = [tmp_path / "a.wav", tmp_path / "b.wav"]
    for c in clips:
        make_clip(c)
    spec = [mix.Clip(1.25, 1.0), mix.Clip(1.0, 2.0)]
    dub = tmp_path / "dub.wav"
    assert mix.dub_track([(str(c), k) for c, k in zip(clips, spec, strict=True)], 3.0, str(dub), cancel.Call()) == 0
    script = tmp_path / "graph.txt"
    script.write_text(mix.script(3.0))
    out = tmp_path / f"out.{container}"
    encode(mix.argv(str(video), str(dub), str(script), str(out), container), 3.0, str(out), cancel.Call(), 60)
    return out, spec


def test_mix_keeps_the_video_stream_and_makes_aac_audio(tmp_path):
    # Bug caught: the video re-encoded, or the audio left in the source codec.
    video = tmp_path / "in.mp4"
    make_video(video)
    out, _ = run_mix(tmp_path, video)
    assert streams(out) == {"video": "h264", "audio": "aac"}
    assert probe(str(out), "out.mp4", cancel.Call()).duration == pytest.approx(3.0, abs=0.2)


def test_mix_of_a_webm_uses_opus_because_webm_cannot_hold_aac(tmp_path):
    # Bug caught: AAC in a webm, which ffmpeg refuses.
    video = tmp_path / "in.webm"
    make_video(video, "libvpx-vp9")
    out, _ = run_mix(tmp_path, video, "webm")
    assert streams(out) == {"video": "vp9", "audio": "opus"}


def test_the_original_is_15_db_down_while_a_clip_plays(tmp_path):
    # Bug caught: no duck, or the wrong amount, or the original dropped from the mix.
    video = tmp_path / "in.mp4"
    make_video(video)
    out, _ = run_mix(tmp_path, video)
    for start in (0.1, 1.1):  # before any clip, and while the first clip plays
        drop = rms(video, start, 0.3, bandpass=True) - rms(out, start, 0.3, bandpass=True)
        assert drop == pytest.approx(15, abs=1.0)


def test_the_graph_has_two_inputs_and_holds_no_text():
    # Bug caught: the original not ducked, the dub track not mixed in, or text in the graph or command line.
    text = mix.script(3.0)
    assert text == ("[0:a:0]volume=-15dB,apad=whole_dur=3.000[bg];\n"
                    "[bg][1:a]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.95:level=0[out]\n")
    argv = mix.argv("v.mp4", "dub.wav", "g.txt", "o.mp4", "mp4")
    assert mix.graph_option() in argv and "-filter_complex" not in argv


def samples(*values):
    return array("f", values)


def test_clips_are_placed_at_their_sample_and_overlaps_sum_clipped():
    # Bug caught: a clip placed at the wrong sample, overlaps replacing instead of adding, a sum over 1.0, or a write past the end.
    track = mix.Track(1.0)
    assert len(track.buf) == mix.RATE
    assert not track.add(samples(0.25, 0.25, 0.25), 0.5)
    at = int(0.5 * mix.RATE)
    assert list(track.buf[at - 1:at + 4]) == [0.0, 0.25, 0.25, 0.25, 0.0]
    assert not track.add(samples(0.5, 0.9, 0.7), 0.5 + 1 / mix.RATE)
    assert list(track.buf[at:at + 5]) == pytest.approx([0.25, 0.75, 1.0, 0.7, 0.0])


def test_a_clip_running_past_the_end_is_cut_and_counted():
    # Bug caught: audio longer than the video, or a clip cut off at the end that is not reported.
    track = mix.Track(1.0)
    assert track.add(samples(*([0.1] * 100)), 1.0 - 40 / mix.RATE)
    assert len(track.buf) == mix.RATE and track.buf[-1] == pytest.approx(0.1) and track.buf[-41] == 0.0
    assert track.add(samples(0.1), 5.0)  # entirely after the end


def test_a_thousand_clips_still_make_a_command_with_two_inputs():
    # Bug caught: one ffmpeg input per clip, which fails past the open-file limit.
    track = mix.Track(1800.0)
    for k in range(1000):
        track.add(samples(0.1, 0.1), k * 1.5)
    argv = mix.argv("v.mp4", "dub.wav", "g.txt", "o.mp4", "mp4")
    assert argv.count("-i") == 2


def test_the_dub_track_is_a_wav_as_long_as_the_video_and_reports_progress(tmp_path):
    # Bug caught: a track shorter than the video (the mix would end early), or no progress during the speed-up.
    clip = tmp_path / "c.wav"
    make_clip(clip, 1.0)
    seen = []
    dst = tmp_path / "dub.wav"
    cut = mix.dub_track([(str(clip), mix.Clip(2.0, 0.5))] * 2, 3.0, str(dst), cancel.Call(), lambda k, n: seen.append((k, n)))
    assert cut == 0 and seen == [(1, 2), (2, 2)]
    assert probe(str(dst), "dub.wav", cancel.Call()).duration == pytest.approx(3.0, abs=0.01)
    track = mix.sped_up(str(dst), 1.0, cancel.Call())  # read back through ffmpeg: it accepts the float WAV
    peak = lambda a, b: max(abs(x) for x in track[int(a * mix.RATE):int(b * mix.RATE)])  # noqa: E731
    assert peak(0.6, 0.8) > 0.1 and peak(1.1, 3.0) < 0.01  # speech where the clip is (0.5 s at 2x), silence after
