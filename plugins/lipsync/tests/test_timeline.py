import pytest

from clients import wire
from work import timeline
from work.timeline import FPS


def real_frames(plan):
    return sum(c.real for c in plan.chunks)


def test_longer_audio_holds_the_last_frame_and_warns():
    # catches: output shorter than the audio (AC4: 8 s of audio on a 5 s video gives 8 s)
    p = timeline.plan(5.0, 8.0)
    assert p.frames == 8 * FPS and real_frames(p) == 5 * FPS
    assert p.warning and "held" in p.warning


def test_shorter_audio_cuts_the_video_without_a_hold_warning():
    # catches: video kept past the audio (AC4: 3 s of audio gives 3 s)
    p = timeline.plan(5.0, 3.0)
    assert p.frames == 3 * FPS and real_frames(p) == 3 * FPS
    assert not p.warning or "held" not in p.warning


def test_equal_lengths_make_no_warning():
    assert timeline.plan(4.0, 4.0).warning is None


def test_25_seconds_make_three_chunks_of_at_most_10_seconds_that_tile_the_frames():
    # catches: a chunk over 10 s, a gap or overlap between chunks (AC9)
    p = timeline.plan(25.0, 25.0)
    assert [c.count for c in p.chunks] == [250, 250, 125]
    assert [c.start for c in p.chunks] == [0, 250, 500]
    assert all(c.count <= 10 * FPS for c in p.chunks)


def test_chunk_that_straddles_the_end_of_the_video_has_real_frames_then_held_ones():
    # catches: real frames counted past the video end, so frames are asked of a decoder that has none
    p = timeline.plan(11.0, 12.0)
    assert [(c.count, c.real) for c in p.chunks] == [(250, 250), (50, 25)]


def test_chunk_wholly_past_the_video_has_no_real_frames():
    p = timeline.plan(2.0, 13.0)
    assert [(c.count, c.real) for c in p.chunks] == [(250, 50), (75, 0)]


def test_a_very_short_audio_still_makes_one_frame():
    # catches: an empty plan (and no output) for audio under half a frame
    assert timeline.plan(3.0, 0.01).frames == 1


def spans(frames, pixels):
    return timeline.batches(frames, pixels)


def test_frames_are_packed_until_the_next_one_would_pass_the_byte_budget(monkeypatch):
    # catches: a chunk of big frames over the body limit, or a frame bigger than the budget that loops forever
    monkeypatch.setattr(wire, "CHUNK_BYTES", 5000)
    frames = [b"x" * 1000] * 5 + [b"y" * 10_000] + [b"z" * 1000]
    assert spans(frames, 100) == [(0, 2), (2, 4), (4, 5), (5, 6), (6, 7)]


def test_4k_frames_are_split_by_the_pixel_budget():
    # catches: 250 4K frames in one request (a server out of memory)
    got = spans([b"x"] * 250, 3840 * 2160)
    assert [b - a for a, b in got] == [36] * 6 + [34]
    assert got[0][0] == 0 and all(x[1] == y[0] for x, y in zip(got, got[1:]))
    assert all((b - a) * 3840 * 2160 <= wire.MAX_PIXELS for a, b in got)


def test_the_audio_of_a_chunk_has_real_neighbouring_audio_either_side_but_none_past_the_track():
    # catches: edge audio read from the wrong place, or a pad declared for audio that is not there
    fb = timeline.FRAME_BYTES
    pcm = b"".join(bytes([i]) * fb for i in range(100))
    span, pad = timeline.audio_span(pcm, 40, 20, 100)
    assert (len(span), pad) == (30 * fb, (5 * 640, 5 * 640))
    assert span[0] == 35 and span[-1] == 64
    span, pad = timeline.audio_span(
        pcm[: 95 * fb], 90, 10, 100
    )  # audio shorter than the plan: zeros, no pad past the end
    assert (len(span), pad, span[-1]) == (15 * fb, (5 * 640, 0), 0)
    assert timeline.audio_span(pcm, 0, 20, 100)[1] == (0, 5 * 640)


@pytest.mark.parametrize("seconds", [0.5, 9.99, 10.0, 10.04, 59.9])
def test_frames_are_the_audio_seconds_at_25_fps(seconds):
    assert timeline.plan(60.0, seconds).frames == round(seconds * FPS)
