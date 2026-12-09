import io

import pytest
from conftest import (
    comment,
    duration,
    frame_rate,
    frame_size,
    frames_of,
    make_audio,
    make_video,
    needs_ffmpeg,
    streams,
)
from PIL import Image

from media import encode, frames
from plugkit.cancel import Failure

pytestmark = needs_ffmpeg


class Call:
    def cancelled(self):
        return False

    def track(self, proc):
        pass


def decode_all(path, limit, step):
    with frames.Decoder(str(path), limit, Call()) as d:
        out = []
        while chunk := d.read(step):
            out.append(chunk)
    return out


def test_decoder_gives_25_fps_frames_in_chunks_without_gaps_or_repeats(tmp_path):
    # catches: a 30 fps clip decoded at its own rate (drift against the 25 fps audio), or chunk edges losing or
    # repeating a frame
    path = tmp_path / "v.mp4"
    make_video(path, seconds=2, rate=30, size="64x48")
    chunks = decode_all(path, 1000, 20)
    assert [len(c) for c in chunks] == [20, 20, 10]
    flat = [f for c in chunks for f in c]
    whole = [f for c in decode_all(path, 1000, 1000) for f in c]
    assert flat == whole
    assert len(set(flat)) > 40  # a moving pattern: the frames are not all the same one
    assert Image.open(io.BytesIO(flat[0])).size == (64, 48)


def test_decoder_stops_at_the_limit(tmp_path):
    # catches: decoding the whole video when the audio is shorter
    path = tmp_path / "v.mp4"
    make_video(path, seconds=2, rate=25)
    assert sum(len(c) for c in decode_all(path, 17, 10)) == 17


def test_decoder_of_a_broken_file_fails_instead_of_returning_nothing(tmp_path):
    # catches: a decode error treated as an empty video
    (tmp_path / "v.mp4").write_bytes(b"junk")
    with pytest.raises(Failure, match="ffmpeg"):
        decode_all(tmp_path / "v.mp4", 10, 10)


def test_decoder_fails_when_ffmpeg_dies_after_some_frames(tmp_path):
    # catches: a mid-stream decode failure that only counts when no frame came back (the rest silently held)
    import sys

    buf = io.BytesIO()
    Image.new("RGB", (16, 16), "red").save(buf, "JPEG")
    script = f"import sys; sys.stdout.buffer.write(bytes.fromhex('{buf.getvalue().hex()}') * 3); sys.exit(3)"
    d = frames.Decoder("unused", 10, Call())
    d.cmd = [sys.executable, "-c", script]
    with d, pytest.raises(Failure, match="ffmpeg failed"):
        d.read(10)  # three frames and then the end: the exit code still counts


def test_marker_split_across_reads_still_cuts_the_frames_in_the_same_places(tmp_path, monkeypatch):
    # catches: the resumed marker search starting past a 0xFF 0xD9 that arrived in two reads
    path = tmp_path / "v.mp4"
    make_video(path, seconds=1, rate=25, size="64x48")
    whole = decode_all(path, 1000, 1000)
    monkeypatch.setattr(frames, "READ", 7)
    assert decode_all(path, 1000, 1000) == whole


def jpegs(n, size=(64, 48)):
    out = []
    for i in range(n):
        buf = io.BytesIO()
        Image.new("RGB", size, (i * 5 % 256, 90, 160)).save(buf, "JPEG", quality=95)
        out.append(buf.getvalue())
    return out


@pytest.mark.parametrize(
    ("ext", "video", "audio"),
    [(".mp4", "h264", "aac"), (".mov", "h264", "aac"), (".mkv", "h264", "aac"), (".webm", "vp9", "opus")],
)
def test_result_has_the_codecs_one_audio_track_25_fps_the_size_and_the_ai_tag(tmp_path, ext, video, audio):
    # catches: wrong codec for a container, the source audio left in, a missing tag, a changed frame rate or size
    # (AC5, AC6)
    src = tmp_path / "a.wav"
    make_audio(src, seconds=2, rate=44100, channels=2)
    part, out = tmp_path / "v.part.mkv", tmp_path / f"o{ext}"
    with encode.Encoder(ext, str(part), Call()) as enc:
        for j in jpegs(50):
            enc.write(j)
        enc.finish()
    encode.mux(str(part), str(src), ext, str(out), Call())
    assert streams(out) == [("video", video), ("audio", audio)]
    assert (frame_rate(out), frame_size(out)) == (25, (64, 48))
    assert "AI-altered" in comment(out) and "MuseTalk" in comment(out)
    assert duration(out) == pytest.approx(2.0, abs=0.1)
    assert len(frames_of(out)) == 50


def test_odd_frame_size_is_cropped_to_even_so_h264_still_encodes(tmp_path):
    # catches: yuv420p refusing an odd size (a 1 px crop beats a failed run)
    part = tmp_path / "v.part.mkv"
    with encode.Encoder(".mp4", str(part), Call()) as enc:
        for j in jpegs(5, (65, 49)):
            enc.write(j)
        enc.finish()
    assert frame_size(part) == (64, 48)
