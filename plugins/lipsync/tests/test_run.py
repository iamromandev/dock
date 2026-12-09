import math

import pytest
from conftest import (
    FACE,
    comment,
    duration,
    ff,
    frame_rate,
    frame_size,
    frames_of,
    make_audio,
    make_video,
    needs_ffmpeg,
    streams,
)

pytestmark = needs_ffmpeg


def psnr(a, b, box=None):
    """PSNR in dB of two RGB images, ignoring the pixels inside `box` (x1, y1, x2, y2)."""
    from PIL import ImageChops

    if box:
        a, b = a.copy(), b.copy()
        for img in (a, b):
            img.paste((0, 0, 0), box)
    data = ImageChops.difference(a, b).tobytes()
    mse = sum(v * v for v in data) / len(data)
    return 99.0 if mse == 0 else 10 * math.log10(255**2 / mse)


SMOOTH = "gradients=size=96x64:rate=25:duration=2"  # codecs treat it kindly: the PSNR check is about the pipeline, not noise


def lipsync(
    host, tmp, video="v.mp4", audio="a.wav", seconds=2.0, rate=25, a_seconds=None, source=None, **server
):
    """Makes `video` (if a name) and `audio` in the in folder and runs the command; returns the Host."""
    h = host(**server)
    if video:
        make_video(h.inn / video, seconds=seconds, rate=rate, source=source)
    if audio:
        make_audio(h.inn / audio, seconds=a_seconds or seconds, rate=44100, channels=2)
    h.run({"video": video, "audio": audio} if audio else {"video": video})
    return h


def test_happy_path_writes_the_tagged_result_with_the_face_changed_and_the_rest_not(host, tmp_path):
    # catches: pixels outside the face box altered or the face left alone (AC2), the tag, codecs and size (AC1, AC5, AC6)
    h = lipsync(host, tmp_path, source=SMOOTH)
    assert "error" not in h.answer, h.said()
    assert h.files() == ["v.lipsync.mp4"]
    out = h.cwd / "v.lipsync.mp4"
    assert streams(out) == [("video", "h264"), ("audio", "aac")]
    assert (frame_rate(out), frame_size(out)) == (25, (96, 64))
    assert "AI-altered" in comment(out)
    assert duration(out) == pytest.approx(2.0, abs=0.1)
    before, after = frames_of(h.inn / "v.mp4"), frames_of(out)
    assert len(after) == 50
    x1, y1, x2, y2 = FACE
    assert all(
        f.getpixel(((x1 + x2) // 2, (y1 + y2) // 2)) == pytest.approx((255, 255, 255), abs=12) for f in after
    )
    assert min(psnr(a, b, FACE) for a, b in zip(before, after)) >= 35
    assert h.leftovers() == []


def test_a_30_fps_video_comes_out_at_25_fps_with_the_audios_length(host, tmp_path):
    # catches: the video kept at 30 fps (drift against the 25 fps audio features) or a length that is not the audio's
    h = lipsync(host, tmp_path, rate=30, seconds=2.0, a_seconds=1.6)
    out = h.cwd / "v.lipsync.mp4"
    assert frame_rate(out) == 25 and duration(out) == pytest.approx(1.6, abs=0.1)
    assert h.server and h.server.requests[0][0] == 25.0


def test_longer_audio_holds_the_last_frame_with_a_warning_and_shorter_audio_cuts(host, tmp_path):
    # catches: output length that is the video's, not the audio's (AC4)
    h = lipsync(host, tmp_path, seconds=2.0, a_seconds=3.2)
    assert duration(h.cwd / "v.lipsync.mp4") == pytest.approx(3.2, abs=0.1)
    assert len(frames_of(h.cwd / "v.lipsync.mp4")) == 80
    assert any("held" in m for m in h.logs("warn"))
    (h.cwd / "v.lipsync.mp4").unlink()
    make_audio(h.inn / "a.wav", seconds=0.8)
    h.run({"video": "v.mp4", "audio": "a.wav"})
    assert duration(h.cwd / "v.lipsync.mp4") == pytest.approx(0.8, abs=0.1)


def test_frames_without_a_face_are_unchanged_and_a_warning_counts_them(host, tmp_path):
    # catches: a no-face frame painted anyway (AC3)
    h = lipsync(host, tmp_path, miss={(1, 3), (1, 4)}, source=SMOOTH)
    before, after = frames_of(h.inn / "v.mp4"), frames_of(h.cwd / "v.lipsync.mp4")
    x1, y1, x2, y2 = FACE
    centre = ((x1 + x2) // 2, (y1 + y2) // 2)
    assert [
        i for i, f in enumerate(after) if f.getpixel(centre) != pytest.approx((255, 255, 255), abs=12)
    ] == [3, 4]
    assert all(
        psnr(before[i], after[i]) >= 25 for i in (3, 4)
    )  # the stand-in answers red there: it must not be used
    assert any("2 of 50" in m for m in h.logs("warn"))


def test_fewer_than_half_the_frames_with_a_face_stops_with_the_message_and_leaves_nothing(host, tmp_path):
    # catches: a result written when most frames have no speaker (AC3, AC10)
    h = lipsync(host, tmp_path, miss_all=True)
    assert "no speaker face found in most frames" in h.said()
    assert h.files() == [] and h.leftovers() == []


def test_exactly_half_with_a_face_is_enough(host, tmp_path):
    # catches: an off-by-one at the 50% boundary ("fewer than 50%" stops)
    h = lipsync(host, tmp_path, miss={(1, i) for i in range(25)})
    assert "error" not in h.answer, h.said()


def test_25_seconds_are_three_requests_of_at_most_10_seconds_and_three_progress_lines(host, tmp_path):
    # catches: one big request or a chunk over 10 s (R11, AC9)
    h = lipsync(host, tmp_path, seconds=25.0)
    assert "error" not in h.answer, h.said()
    assert h.server and [r[1] for r in h.server.requests] == [250, 250, 125]
    assert [r[2] for r in h.server.requests] == [250 * 640, 250 * 640, 125 * 640]
    assert h.server.pads == [
        (0, 3200),
        (3200, 3200),
        (3200, 0),
    ]  # 0.2 s of the neighbouring audio, none past the track
    assert len([m for m in h.logs("info") if m.startswith("chunk ")]) == 3


def test_server_failure_on_the_second_chunk_leaves_no_output_part_or_temp_folder(host, tmp_path):
    # catches: a half-written result or temp folder after a failure (R12, AC10)
    h = lipsync(host, tmp_path, seconds=25.0, fail_from=2)
    assert "HTTP 500" in h.said()
    assert h.files() == [] and h.leftovers() == []


def test_existing_result_is_not_overwritten(host, tmp_path):
    # catches: overwriting v.lipsync.mp4 (AC7)
    h = host()
    make_video(h.inn / "v.mp4")
    make_audio(h.inn / "a.wav")
    (h.cwd / "v.lipsync.mp4").write_bytes(b"mine")
    h.run({"video": "v.mp4", "audio": "a.wav"})
    assert h.files() == ["v.lipsync-2.mp4", "v.lipsync.mp4"]
    assert (h.cwd / "v.lipsync.mp4").read_bytes() == b"mine"


@pytest.mark.parametrize(
    ("inputs", "message"),
    [
        ({"video": "v.gif", "audio": "a.wav"}, ".mp4, .mov, .mkv, .webm"),
        ({"video": "v.mp4", "audio": "a.txt"}, ".wav, .mp3, .m4a, .flac, .ogg"),
        ({"video": "v.mp4"}, "needs the input audio"),
    ],
)
def test_wrong_files_and_a_missing_audio_are_refused_before_the_server_is_called(
    host, tmp_path, inputs, message
):
    # catches: an unsupported file reaching ffmpeg, or a refusal without the supported list (AC1)
    h = host()
    (h.inn / "v.gif").write_bytes(b"x")
    (h.inn / "a.txt").write_bytes(b"x")
    h.run(inputs)
    assert message in h.said() and h.server and h.server.calls == 0
    assert (h.answer["error"]["code"]) == -32602


def test_video_without_a_video_stream_and_audio_without_an_audio_stream_are_refused(host, tmp_path):
    # catches: an audio-only file taken as the video, a silent file taken as the audio (R2)
    h = host()
    make_audio(h.inn / "novideo.mp4")
    make_video(h.inn / "v.mp4")
    make_video(h.inn / "silent.m4a", extra=["-f", "mp4"])
    h.run({"video": "novideo.mp4", "audio": "silent.m4a"})
    assert "no video stream" in h.said()
    h.run({"video": "v.mp4", "audio": "silent.m4a"})
    assert "no audio stream" in h.said()
    assert h.server and h.server.calls == 0


def test_eleven_minute_audio_and_5k_videos_are_refused_before_the_server_is_called(host, tmp_path):
    # catches: input over the limits being decoded (R10, AC8)
    h = host()
    make_audio(h.inn / "a.wav")
    make_audio(h.inn / "long.wav", seconds=660)
    make_video(h.inn / "v.mp4", seconds=2)
    make_video(h.inn / "big.mp4", seconds=1, rate=1, size="5120x2880")
    h.run({"video": "v.mp4", "audio": "long.wav"})
    assert "longer than the 10:00" in h.said()
    h.run({"video": "big.mp4", "audio": "a.wav"})
    assert "larger than the 4K" in h.said()
    assert h.server and h.server.calls == 0


def test_a_long_video_with_short_audio_is_fine_because_the_cut_makes_the_job_short(host, tmp_path):
    # catches: refusing an 11-minute video although only its first 2 s are used
    h = host()
    make_audio(h.inn / "a.wav", seconds=2)
    make_video(h.inn / "long.mp4", seconds=660, rate=1, size="32x24")
    h.run({"video": "long.mp4", "audio": "a.wav"})
    assert "error" not in h.answer, h.said()
    assert duration(h.cwd / "long.lipsync.mp4") == pytest.approx(2.0, abs=0.1)


def test_rotated_video_comes_out_upright_at_its_displayed_size(host, tmp_path):
    # catches: a portrait phone clip sent and written sideways (the probe size and the frames must agree)
    h = host()
    make_video(h.inn / "src.mp4", seconds=2, size="64x48")
    ff("-display_rotation", "90", "-i", str(h.inn / "src.mp4"), "-c", "copy", str(h.inn / "r.mp4"))
    make_audio(h.inn / "a.wav", seconds=2)
    h.run({"video": "r.mp4", "audio": "a.wav"})
    assert "error" not in h.answer, h.said()
    assert frame_size(h.cwd / "r.lipsync.mp4") == (48, 64)
    assert h.server and h.server.sizes == {(48, 64)}


def test_a_truncated_video_fails_and_leaves_nothing_behind(host, tmp_path):
    # catches: the missing second half of a damaged file replaced by a frozen last frame
    h = host()
    make_video(h.inn / "src.mkv", seconds=8, size="64x48")
    data = (h.inn / "src.mkv").read_bytes()
    (h.inn / "cut.mkv").write_bytes(data[: len(data) // 3])
    make_audio(h.inn / "a.wav", seconds=8)
    h.run({"video": "cut.mkv", "audio": "a.wav"})
    assert "ended early" in h.said() or "ffmpeg failed" in h.said()
    assert h.files() == [] and h.leftovers() == []


def test_a_three_chunk_clip_has_the_audios_length_and_frame_count(host, tmp_path):
    # catches: frames dropped or doubled at chunk joins (AC9)
    h = lipsync(host, tmp_path, seconds=25.0)
    out = h.cwd / "v.lipsync.mp4"
    assert duration(out) == pytest.approx(25.0, abs=0.15)
    assert len(frames_of(out)) == 625


def _spy_run(tmp_path, monkeypatch, seconds, on_sync=None):
    """Runs run.produce in this process with a stand-in client.sync; returns (events, processes, cwd, tmp)."""
    import tempfile
    import types

    from clients import client
    from commands import run
    from media import encode, frames
    from plugkit import cancel

    cwd, tmp = tmp_path / "out", tmp_path / "tmp"
    cwd.mkdir()
    tmp.mkdir()
    monkeypatch.setenv("TMPDIR", str(tmp))
    monkeypatch.setattr(tempfile, "tempdir", None)
    make_video(tmp_path / "v.mp4", seconds=seconds)
    make_audio(tmp_path / "a.wav", seconds=seconds)
    events, procs = [], []

    def spawn(real):
        def wrapped(*a, **kw):
            r = real(*a, **kw)
            procs.append(r[0])
            return r

        return wrapped

    monkeypatch.setattr(frames, "spawn", spawn(frames.spawn))
    monkeypatch.setattr(encode, "spawn", spawn(encode.spawn))
    real_read, real_write = frames.Decoder.read, encode.Encoder.write

    def read(self, n):
        out = real_read(self, n)
        events.append(("read", len(out)))
        return out

    def write(self, jpeg):
        events.append(("write", 1))
        return real_write(self, jpeg)

    def sync(base, fps, wav_bytes, jpegs, call, pad):
        events.append(("sync", len(jpegs)))
        if on_sync:
            on_sync(len(events))
        return [True] * len(jpegs), jpegs

    monkeypatch.setattr(frames.Decoder, "read", read)
    monkeypatch.setattr(encode.Encoder, "write", write)
    monkeypatch.setattr(client, "sync", sync)
    vinfo = run.probe(str(tmp_path / "v.mp4"), "v.mp4", cancel.Call())
    pcm = run.audio.pcm(str(tmp_path / "a.wav"), cancel.Call(), run.MAX_SECONDS)
    plan = run.timeline.plan(vinfo.video_seconds, len(pcm) / (2 * run.audio.RATE))
    final = str(cwd / "v.lipsync.mp4")
    ctx = types.SimpleNamespace(call=cancel.Call(), cwd=str(cwd))
    args = (ctx, str(tmp_path / "v.mp4"), str(tmp_path / "a.wav"), "v.mp4", ".mp4", plan, pcm)
    args += (vinfo.width * vinfo.height, "http://x", final, lambda: final)
    return run, args, events, procs, cwd, tmp


def test_streaming_holds_at_most_one_chunk_of_frames_between_decoder_and_encoder(tmp_path, monkeypatch):
    # catches: all chunks decoded before any is encoded (memory grows with the video, AC9/NFR5)
    run, args, events, procs, cwd, tmp = _spy_run(tmp_path, monkeypatch, 25.0)
    run.produce(*args)
    held = peak = 0
    for kind, n in events:
        if kind == "read":
            held += n
        elif kind == "write":
            held -= 1
        peak = max(peak, held)
    assert peak <= 250  # one chunk of 10 s
    assert sum(n for k, n in events if k == "sync") == 625


def test_a_cancel_between_chunks_kills_the_decoder_and_encoder_and_leaves_nothing(tmp_path, monkeypatch):
    # catches: ffmpeg processes, temp folder or output part left after a cancel (AC10)
    from plugkit import cancel

    run, args, events, procs, cwd, tmp = _spy_run(
        tmp_path, monkeypatch, 25.0, on_sync=lambda n: cancel.cancelled.set()
    )
    try:
        with pytest.raises(cancel.Cancelled):
            run.produce(*args)
    finally:
        cancel.cancelled.clear()
    assert [k for k, _ in events].count("sync") == 1  # the second chunk was never requested
    assert list(cwd.iterdir()) == [] and list(tmp.iterdir()) == []
    assert len(procs) == 2 and all(p.poll() is not None for p in procs)


def test_a_cancel_while_the_server_works_on_a_chunk_answers_cancelled_and_leaves_nothing(host, tmp_path):
    # catches: a cancel that waits for the server's answer or leaves files (AC10)
    h = host(delay=3)
    make_video(h.inn / "v.mp4", seconds=25.0)
    make_audio(h.inn / "a.wav", seconds=25.0)
    answer = h.run({"video": "v.mp4", "audio": "a.wav"}, cancel_in_flight=True)
    assert answer["error"]["code"] == -32800
    assert h.files() == [] and h.leftovers() == []
