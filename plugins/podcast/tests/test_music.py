"""audio.music.load (copied from plugins/video/tests/test_music.py): one safe read of a small PCM WAV with real audio in it, within the sizes ffmpeg mixes."""

import os
import struct
import threading
import wave

import pytest

from audio import music
from plugkit.cancel import Failure


def make_wav(path, channels=1, frames=100, rate=8000, width=2):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(width)
        w.setframerate(rate)
        w.writeframes(b"\x01" * width * channels * frames)
    return path


def raw_wav(path, claimed_bytes, data=b""):
    """A mono 16-bit 8 kHz WAV whose data chunk claims `claimed_bytes` but holds only `data`."""
    fmt = struct.pack("<HHIIHH", 1, 1, 8000, 16000, 2, 16)
    body = b"WAVE" + b"fmt " + struct.pack("<I", 16) + fmt + b"data" + struct.pack("<I", claimed_bytes) + data
    path.write_bytes(b"RIFF" + struct.pack("<I", len(body)) + body)
    return path


@pytest.mark.parametrize("channels", [1, 2])
def test_good_wav_returns_its_bytes(tmp_path, channels):
    # catches: a stereo or mono PCM WAV wrongly refused, or something other than the file's bytes returned
    path = make_wav(tmp_path / "a.wav", channels)
    assert music.load(str(path), "a.wav", 10_000) == path.read_bytes()


def test_over_the_limit_is_refused_with_the_name(tmp_path):
    # catches: the size limit not applied
    path = make_wav(tmp_path / "big.wav")
    with pytest.raises(Failure, match=r"big\.wav"):
        music.load(str(path), "big.wav", 10)


def test_text_file_named_wav_is_refused(tmp_path):
    # catches: trusting the extension instead of reading the WAV header
    path = tmp_path / "fake.wav"
    path.write_text("not audio at all")
    with pytest.raises(Failure, match=r"fake\.wav"):
        music.load(str(path), "fake.wav", 10_000)


def test_zero_frame_wav_is_refused(tmp_path):
    # catches: an empty track that would make ffmpeg loop forever on nothing
    path = make_wav(tmp_path / "empty.wav", frames=0)
    with pytest.raises(Failure, match=r"empty\.wav"):
        music.load(str(path), "empty.wav", 10_000)


@pytest.mark.parametrize("claimed", [0, 2000])
def test_header_claiming_data_that_is_not_there_is_refused(tmp_path, claimed):
    # catches: a lying header (frames claimed, no or too little real data) that hangs ffmpeg's endless loop
    if claimed == 0:
        path = raw_wav(tmp_path / "lie.wav", 2000, b"")
    else:
        path = raw_wav(tmp_path / "lie.wav", claimed, b"\x01\x00" * 10)
    with pytest.raises(Failure, match=r"lie\.wav"):
        music.load(str(path), "lie.wav", 10_000)


@pytest.mark.parametrize("kind", ["fifo", "symlink", "dir"])
def test_only_a_regular_file_is_read(tmp_path, kind):
    # catches: opening a FIFO that blocks, following a symlink, or reading a directory
    target = make_wav(tmp_path / "real.wav")
    path = tmp_path / "m.wav"
    if kind == "fifo":
        os.mkfifo(path)
    elif kind == "symlink":
        os.symlink(target, path)
    else:
        path.mkdir()
    box: list = []

    def attempt():
        try:
            music.load(str(path), "m.wav", 10_000)
        except Failure as e:
            box.append(e)

    t = threading.Thread(target=attempt, daemon=True)
    t.start()
    t.join(5)
    assert not t.is_alive(), "load hung"
    assert box and "m.wav" in str(box[0])


@pytest.mark.parametrize(("kwargs", "reason"), [
    ({"channels": 3}, "channel"),
    ({"channels": 200}, "channel"),
    ({"rate": 1}, "rate"),
])
def test_sizes_ffmpeg_cannot_mix_are_refused(tmp_path, kwargs, reason):
    # catches: odd channel counts or sample rates reaching ffmpeg
    path = make_wav(tmp_path / "w.wav", **kwargs)
    with pytest.raises(Failure, match=rf"w\.wav.*{reason}"):
        music.load(str(path), "w.wav", 100_000)
