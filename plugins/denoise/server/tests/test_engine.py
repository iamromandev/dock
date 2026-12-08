"""The real DeepFilterNet3 engine. Slow and needs the model: run with DENOISE_MODEL=1."""

import os
import shutil
import subprocess
import time
import wave

import numpy as np
import pytest

pytestmark = pytest.mark.skipif(os.environ.get("DENOISE_MODEL") != "1", reason="set DENOISE_MODEL=1 to run")
RATE = 48000


@pytest.fixture(scope="module")
def engine():
    from engine import DfnEngine

    return DfnEngine()


@pytest.fixture(scope="module")
def speech(tmp_path_factory):
    """About 8 s of clean mono speech at 48 kHz from macOS `say`."""
    if not shutil.which("say") or not shutil.which("afconvert"):
        pytest.skip("macOS say is not available")
    d = tmp_path_factory.mktemp("speech")
    text = "The quick brown fox jumps over the lazy dog. Pack my box with five dozen liquor jugs. How vexingly quick daft zebras jump."
    subprocess.run(["say", "-o", str(d / "s.aiff"), text], check=True)
    subprocess.run(["afconvert", "-f", "WAVE", "-d", "LEI16@48000", "-c", "1", str(d / "s.aiff"), str(d / "s.wav")], check=True)
    with wave.open(str(d / "s.wav")) as w:
        return np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(np.float32) / 32768


def noisy(clean, snr_db=5.0):
    noise = np.random.default_rng(0).standard_normal(len(clean)).astype(np.float32)
    noise *= np.sqrt(np.mean(clean**2) / 10 ** (snr_db / 10) / np.mean(noise**2))
    return clean + noise


def snr(ref, x):
    return 10 * np.log10(np.sum(ref**2) / np.sum((x - ref) ** 2))


def test_noise_is_reduced_by_at_least_10_db(engine, speech):
    x = noisy(speech)
    out = engine.denoise(x[:, None])[:, 0]
    assert snr(speech, out) - snr(speech, x) >= 10


def test_a_minute_takes_at_most_30_seconds(engine, speech):
    x = np.resize(noisy(speech), 60 * RATE)[:, None]
    start = time.perf_counter()
    out = engine.denoise(x)
    assert time.perf_counter() - start <= 30
    assert out.shape == x.shape


def test_stereo_keeps_two_channels_and_the_length(engine, speech):
    x = noisy(speech)
    stereo = np.stack([x, x[::-1].copy()], axis=1)
    out = engine.denoise(stereo)
    assert out.shape == stereo.shape
    assert not np.allclose(out[:, 0], out[:, 1])
