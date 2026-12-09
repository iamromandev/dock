"""`choose` is a plain unit test. The engine on real weights is gated by LIPSYNC_MODEL=1 (see the bottom): it downloads the
MuseTalk weights (about 4 GB) and two public-domain Wikimedia Commons clips on first use, and takes minutes."""

import os
import subprocess
import time
import wave
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import engine
import weights

VIDEO = (
    "https://upload.wikimedia.org/wikipedia/commons/c/c1/Statement_by_Federal_Reserve_Chair_Jerome_H._Powell.webm",
    "6da607d30b24b58352a129642a192b9348c524fe099f7c00c591082ef793b3a9",
)
AUDIO = (
    "https://upload.wikimedia.org/wikipedia/commons/1/17/Joe_Biden_presidential_inaugural_address_clip.ogv",
    "251b46461e516b2edc577de3562bd9bea80d1806d994e04bf9dbeef5a3c21b05",
)
SYNCNET = (
    "http://www.robots.ox.ac.uk/~vgg/software/lipsync/data/syncnet_v2.model",
    "961e8696f888fce4f3f3a6c3d5b3267cf5b343100b238e79b2659bff2c605442",
)
MAX_SECONDS = 300  # NFR1: a 10 s 720p clip on 4 CPU cores (the spike measured 272 s on MPS)
MIN_CONFIDENCE = 4.0  # SyncNet confidence of the output (natural speech scores about 6 to 9)
MIN_GAIN = 3.0  # over the original video with the new audio (the spike measured 0.6 against 6.6)


@pytest.mark.parametrize(
    ("args", "want"),
    [
        ((None, None, True, True), ("mps", "fp16")),
        ((None, None, False, True), ("cuda", "fp16")),
        ((None, None, False, False), ("cpu", "fp32")),
        (("cpu", None, True, False), ("cpu", "fp32")),
        (("mps", "fp32", True, False), ("mps", "fp32")),
    ],
)
def test_device_and_dtype_follow_the_hardware_unless_overridden(args, want):
    # catches: fp16 on the CPU (very slow, wrong results) or an ignored override
    assert engine.choose(*args) == want


@pytest.mark.parametrize("args", [("tpu", None, False, False), (None, "bf16", False, False)])
def test_unknown_device_or_dtype_is_refused(args):
    # catches: a typo in the env override silently falling back
    with pytest.raises(ValueError):
        engine.choose(*args)


class FakeAudio:
    """The AudioProcessor's contract without Whisper: chunk k of the answer is the number k, one per whole frame."""

    def __init__(self):
        self.feature_extractor = lambda samples, return_tensors, sampling_rate: SimpleNamespace(
            input_features=samples
        )

    def get_whisper_chunk(self, feats, device, dtype, whisper, length, fps):
        import math

        import torch

        n = math.floor(length / 16000 * fps)
        return torch.arange(n, dtype=torch.float32).reshape(n, 1, 1)


def features(pcm, count, pad=(0, 0)):
    eng: Any = object.__new__(engine.MuseTalkEngine)
    eng.audio, eng.device, eng.dtype, eng.whisper = FakeAudio(), "cpu", None, None
    return eng._features(pcm, count, 25, pad)[:, 0, 0].tolist()


def test_one_frame_with_almost_no_audio_is_padded_not_a_crash():
    # catches: an IndexError on the empty chunk list (a 500) for audio shorter than a frame
    assert features(b"", 1) == [0.0]
    assert features(b"\0\0" * 100, 2) == [0.0, 1.0]


def test_the_padding_audio_is_dropped_from_the_features_so_they_align_to_the_frames():
    # catches: features of the neighbouring audio used for the first frames (lips a fifth of a second early)
    pcm = b"\0\0" * (13 * 640)  # 5 frames of pad, 3 of the chunk, 5 of pad
    assert features(pcm, 3, pad=(3200, 3200)) == [5.0, 6.0, 7.0]


def test_a_frame_that_cannot_be_blended_is_counted_and_keeps_the_original():
    # catches: `except: pass` hiding that frames silently lost the redraw
    import queue

    q: queue.Queue = queue.Queue()
    for i in range(3):
        q.put((i, i))
    q.put(None)

    def one(i, crop):
        if i == 1:
            raise ValueError("no face parse")
        return b"jpeg"

    done, failed = {}, []
    engine.consume(q, one, done, failed)
    assert (done, [i for i, _ in failed]) == ({0: b"jpeg", 2: b"jpeg"}, [1])


def cached(url_sha, name, cache):
    """A pinned download in the test cache; skips the test when the network is not there."""
    url, sha = url_sha
    path = cache / name
    if not path.is_file():
        part = path.with_name(name + ".part")
        try:
            weights.download(url, part, sha)
        except RuntimeError as e:
            if "sha256" in str(e):
                raise
            pytest.skip(f"offline: {e}")
        os.replace(part, path)
    return path


def ffmpeg(*args):
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", *args], check=True)


def wav_pcm(path):
    with wave.open(str(path), "rb") as w:
        return w.readframes(w.getnframes())


def video_with_audio(frames, audio, out):
    """Encodes the JPEG frame files and the WAV into one 25 fps mp4."""
    ffmpeg(
        "-framerate",
        "25",
        "-i",
        str(frames / "f%05d.jpg"),
        "-i",
        str(audio),
        "-c:v",
        "libx264",
        "-crf",
        "18",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-shortest",
        str(out),
    )


@pytest.mark.skipif(
    os.environ.get("LIPSYNC_MODEL") != "1", reason="set LIPSYNC_MODEL=1 to run the model (minutes, ~4 GB)"
)
def test_ten_second_720p_clip_syncs_in_time_and_scores_above_the_unsynced_baseline(tmp_path):
    # catches: a broken pipeline (misaligned audio features, wrong crop, blend) that still returns frames, or a regression
    # past the 5 minute budget
    import syncnet_score

    cache = Path(
        os.environ.get("DOCK_LIPSYNC_TEST_CACHE") or Path.home() / ".cache" / "dock" / "lipsync-test"
    )
    cache.mkdir(parents=True, exist_ok=True)
    video, audio_src, syncnet = (
        cached(VIDEO, "powell.webm", cache),
        cached(AUDIO, "biden.ogv", cache),
        cached(SYNCNET, "syncnet_v2.model", cache),
    )
    src = tmp_path / "src"
    src.mkdir()
    ffmpeg(
        "-ss",
        "6",
        "-t",
        "10",
        "-i",
        str(video),
        "-an",
        "-vf",
        "scale=1280:720,fps=25",
        "-q:v",
        "2",
        str(src / "f%05d.jpg"),
    )
    audio = tmp_path / "a.wav"
    ffmpeg(
        "-t", "10", "-i", str(audio_src), "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(audio)
    )
    frames = [p.read_bytes() for p in sorted(src.glob("f*.jpg"))]
    assert len(frames) == 250

    eng = (
        engine.MuseTalkEngine()
    )  # model load is not part of the time budget (the server loads before it listens)
    started = time.monotonic()
    out = eng.sync(frames, wav_pcm(audio), 25.0)
    took = time.monotonic() - started
    assert took <= MAX_SECONDS, f"{took:.0f} s"
    found = [o is not None for o in out]
    assert sum(found) > 0.9 * len(found) and len(out) == len(frames)

    synced = tmp_path / "synced"
    synced.mkdir()
    for i, (jpeg, orig) in enumerate(zip(out, frames, strict=True)):
        (synced / f"f{i:05d}.jpg").write_bytes(jpeg if jpeg is not None else orig)
    video_with_audio(synced, audio, tmp_path / "synced.mp4")
    video_with_audio(src, audio, tmp_path / "baseline.mp4")

    model = syncnet_score.load_model(str(syncnet))
    yunet = str(weights.cache_dir() / "yunet.onnx")  # the engine has just put it there
    _, base = syncnet_score.confidence(model, str(tmp_path / "baseline.mp4"), yunet, tmp_path / "sb")
    _, conf = syncnet_score.confidence(model, str(tmp_path / "synced.mp4"), yunet, tmp_path / "ss")
    print(
        f"sync {took:.0f} s, found {sum(found)}/{len(found)}, SyncNet confidence {conf:.2f} against baseline {base:.2f}"
    )
    assert conf >= MIN_CONFIDENCE and conf >= base + MIN_GAIN
