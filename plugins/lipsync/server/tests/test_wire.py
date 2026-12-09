import io
import json
import tarfile
import wave

import pytest

import wire


def wav(samples, rate=16000, channels=1):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x01\x00" * samples * channels)
    return buf.getvalue()


def tar(members):
    """members: (name, bytes) pairs, or (name, TarInfo type, bytes) for a special entry."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as t:
        for m in members:
            name, data = m[0], m[-1]
            info = tarfile.TarInfo(name)
            if len(m) == 3:
                info.type = m[1]
                info.linkname = "elsewhere"
            else:
                info.size = len(data)
            t.addfile(info, io.BytesIO(data) if len(m) == 2 else None)
    return buf.getvalue()


def request(count=3, fps=25, audio=None, frames=None):
    audio = wav(count * 640) if audio is None else audio
    frames = [bytes([i % 256]) * 10 for i in range(count)] if frames is None else frames
    return wire.pack_request(fps, audio, frames)


def test_request_round_trip_keeps_fps_audio_and_frame_order():
    # catches: frames reordered (name sort by string) or the audio / fps dropped
    frames = [bytes([i]) * 10 for i in range(12)]
    got = wire.unpack_request(request(count=12, frames=frames))
    assert (got.fps, got.frames) == (25, frames)
    assert got.pcm == b"\x01\x00" * (12 * 640)


def test_response_round_trip_keeps_found_flags_and_frames():
    # catches: found flags misaligned with frames
    body = wire.pack_response([True, False, True], [b"a", b"b", b"c"])
    assert wire.unpack_response(body) == ([True, False, True], [b"a", b"b", b"c"])


@pytest.mark.parametrize(
    "name", ["../f00000.jpg", "/etc/passwd", "f0.jpg", "f00000.jpg/../x", "other.txt", "f00000.JPG"]
)
def test_member_names_outside_the_fixed_set_are_refused(name):
    # catches: a member name used as a path or accepted by a loose pattern
    with pytest.raises(wire.WireError):
        wire.unpack(tar([(name, b"x")]))


def test_links_and_duplicates_are_refused():
    # catches: a symlink member or a repeated name overriding an earlier one
    with pytest.raises(wire.WireError):
        wire.unpack(tar([("f00000.jpg", tarfile.SYMTYPE, b"")]))
    with pytest.raises(wire.WireError):
        wire.unpack(tar([("meta.json", b"{}"), ("meta.json", b"{}")]))


def test_garbage_is_not_a_tar():
    # catches: tarfile errors escaping as a 500
    with pytest.raises(wire.WireError):
        wire.unpack(b"not a tar" * 100)


def test_more_than_300_frames_are_refused_even_when_fps_would_allow_it():
    # catches: the count limit only checked against fps
    with pytest.raises(wire.WireError, match="at most 300"):
        wire.unpack_request(request(count=301, fps=60, audio=wav(301 * 267)))


def test_more_than_ten_seconds_of_frames_are_refused():
    # catches: a chunk longer than 10 s (count > 10 * fps) accepted
    with pytest.raises(wire.WireError, match="10 seconds"):
        wire.unpack_request(request(count=251, fps=25))


def test_gap_in_frame_numbers_or_count_mismatch_is_refused():
    # catches: frames shifted against the audio when one is missing
    good = wire.unpack(request(count=3))
    with pytest.raises(wire.WireError):
        wire.unpack_request(tar([(n, v) for n, v in good.items() if n != "f00001.jpg"]))


@pytest.mark.parametrize(
    "audio", [wav(3 * 640, channels=2), wav(3 * 640, rate=44100), wav(10 * 640), b"junk"]
)
def test_audio_must_be_16k_mono_and_cover_the_frames(audio):
    # catches: audio that is the wrong format or length reaching the model (wrong lip timing)
    with pytest.raises(wire.WireError):
        wire.unpack_request(request(count=3, audio=audio))


def test_pad_is_declared_in_samples_and_the_audio_must_cover_it():
    # catches: edge audio that is sent but not accounted for (the length check fails or the features misalign)
    audio = wav(3 * 640 + 1000 + 300)
    got = wire.unpack_request(wire.pack_request(25, audio, [b"x" * 10] * 3, pad=(1000, 300)))
    assert (got.pad, len(got.pcm) // 2) == ((1000, 300), 3 * 640 + 1300)
    with pytest.raises(wire.WireError, match="cover"):
        wire.unpack_request(wire.pack_request(25, wav(3 * 640), [b"x" * 10] * 3, pad=(1000, 300)))


@pytest.mark.parametrize("pad", [[-1, 0], [0], "x", [0.5, 0], [True, 0], [0, 10**9]])
def test_a_bad_pad_is_refused(pad):
    # catches: a negative or giant pad slicing the audio at the wrong place
    meta = json.dumps({"fps": 25, "count": 1, "pad": pad}).encode()
    members = [("meta.json", meta), ("audio.wav", wav(640)), ("f00000.jpg", b"x")]
    with pytest.raises(wire.WireError, match="pad"):
        wire.unpack_request(tar(members))


def test_members_over_the_body_limit_are_refused(monkeypatch):
    # catches: the size cap not applying to the members' sizes
    monkeypatch.setattr(wire, "MAX_BODY", 100)
    with pytest.raises(wire.WireError, match="too large"):
        wire.unpack(tar([("meta.json", json.dumps({"x": "y" * 200}).encode())]))
