"""Splitting long audio into chunks and joining them back with a crossfade."""

import math
from array import array

import pytest

from work import chunks

RATE = 100  # a small rate keeps the arrays short; the functions take it as a parameter


def sine(frames, channels=1, freq=3.0):
    a = array("f")
    for i in range(frames):
        v = math.sin(2 * math.pi * freq * i / RATE)
        a.extend([v] * channels)
    return a


def roundtrip(samples, channels):
    parts = chunks.split(samples, channels, RATE, size=60, overlap=1)
    return parts, chunks.join(parts, channels, RATE, overlap=1)


@pytest.mark.parametrize("seconds", [0.5, 1, 59.99, 60, 60.01, 119, 120, 121, 300.3])
@pytest.mark.parametrize("channels", [1, 2])
def test_length_is_exactly_preserved(seconds, channels):
    samples = sine(round(seconds * RATE), channels)
    parts, out = roundtrip(samples, channels)
    assert len(out) == len(samples)
    assert all(len(p) <= 60 * RATE * channels for p in parts)


def test_chunks_overlap_by_one_second():
    parts, _ = roundtrip(sine(130 * RATE), 1)
    assert len(parts) == 3
    assert parts[0][-RATE:] == parts[1][:RATE]


def test_a_sine_crosses_the_boundaries_without_a_jump():
    samples = sine(200 * RATE)
    _, out = roundtrip(samples, 1)
    step = max(abs(a - b) for a, b in zip(out, out[1:]))
    slope = 2 * math.pi * 3.0 / RATE  # the sine's own steepest step
    assert step <= slope * math.sqrt(2) * 1.01  # equal power adds at most 3 dB of gain inside a seam
    assert max(abs(v) for v in out) <= math.sqrt(2) * 1.001
    assert out[: 59 * RATE] == samples[: 59 * RATE]  # before the first seam nothing changes


def test_the_crossfade_is_equal_power():
    a = array("f", [1.0] * (2 * RATE))
    b = array("f", [1.0] * (2 * RATE))
    out = chunks.join([a, b], 1, RATE, overlap=1)
    assert len(out) == 3 * RATE
    middle = out[2 * RATE - RATE // 2]
    assert middle == pytest.approx(math.sqrt(2), abs=0.05)


def test_consume_frees_each_chunk_and_gives_the_same_audio():
    samples = sine(130 * RATE)
    parts = chunks.split(samples, 1, RATE, size=60, overlap=1)
    expected = chunks.join(list(parts), 1, RATE, overlap=1)
    out = chunks.join(parts, 1, RATE, overlap=1, consume=True)
    assert out == expected and parts == [None] * len(parts)


def test_join_checks_for_a_stop_between_chunks():
    calls = []
    chunks.join(chunks.split(sine(130 * RATE), 1, RATE, size=60, overlap=1), 1, RATE, overlap=1, stop=lambda: calls.append(1))
    assert len(calls) >= 2
