"""text.segments: cleaning a Whisper transcript into dubbing slots."""

import time

import pytest

from text.segments import MAX_CHARS, Seg, clean, slot

RAW = [(0.0, 2.0, "Hello"), (2.0, 4.0, "world")]


def texts(segs):
    return [s.text for s in segs]


def test_sorted_by_start_and_numbered_from_one():
    # catches: segments kept in server order, or numbered from 0
    segs = clean([(5.0, 7.0, "b"), (1.0, 3.0, "a")], 10)
    assert segs == [Seg(1, 1.0, 3.0, "a"), Seg(2, 5.0, 7.0, "b")]


def test_overlaps_are_clipped_to_the_next_start():
    # catches: a slot running into the next segment's
    segs = clean([(0.0, 5.0, "a"), (3.0, 6.0, "b")], 10)
    assert [(s.start, s.end) for s in segs] == [(0.0, 3.0), (3.0, 6.0)]


@pytest.mark.parametrize("junk", ["", "   ", "[Music]", "(applause)", "♪ la la ♪", "[Music] (laughs)", "♪♪"])
def test_non_speech_segments_are_dropped(junk):
    # catches: a silent or sound-effect segment being translated and voiced
    assert texts(clean([(0.0, 2.0, junk), (2.0, 4.0, "kept")], 10)) == ["kept"]


def test_bracket_with_speech_is_kept():
    # catches: dropping any text that merely contains a bracket
    assert texts(clean([(0.0, 2.0, "[Music] hello")], 10)) == ["[Music] hello"]


def test_short_slot_merges_into_the_next():
    # catches: a 0.2 s slot being voiced alone, or its text being lost
    segs = clean([(0.0, 0.2, "Oh"), (0.2, 3.0, "well")], 10)
    assert segs == [Seg(1, 0.0, 3.0, "Oh well")]


def test_short_last_slot_is_merged_into_the_previous_one():
    # catches: a 0.1 s last clip voiced alone, and cut off at the video's end
    segs = clean([(0.0, 2.0, "a"), (2.0, 2.1, "b")], 2.1)
    assert segs == [Seg(1, 0.0, 2.1, "a b")]


def test_a_lone_short_segment_is_kept():
    # catches: a crash or loss when a short last segment has nothing to merge into
    assert texts(clean([(0.0, 0.1, "a")], 0.1)) == ["a"]


def test_zero_length_and_chains_of_short_segments_merge_forward():
    # catches: a zero-length slot kept alone (divide by zero later), or a chain losing text or its first start
    assert clean([(0.0, 2.0, "a"), (2.0, 2.0, "b"), (2.0, 4.0, "c")], 10) == [Seg(1, 0.0, 2.0, "a"), Seg(2, 2.0, 4.0, "b c")]
    assert clean([(0.0, 0.1, "a"), (0.1, 0.2, "b"), (0.2, 3.0, "c")], 10) == [Seg(1, 0.0, 3.0, "a b c")]


def test_a_long_run_of_notes_is_fast_and_decided_by_the_words():
    # catches: catastrophic backtracking in the non-speech pattern (exponential in the notes)
    began = time.perf_counter()
    kept = clean([(0.0, 2.0, "♪ " * 200 + "x"), (2.0, 4.0, "♪ " * 200)], 10)
    assert time.perf_counter() - began < 0.1
    assert texts(kept) == ["♪ " * 200 + "x"]


def test_text_is_capped():
    # catches: an unbounded line reaching the model and the voice
    [seg] = clean([(0.0, 2.0, "x" * 5000)], 10)
    assert len(seg.text) == MAX_CHARS == 1000


def test_slot_is_the_gap_to_the_next_start_or_the_end():
    # catches: the last slot using its own end instead of the video's duration
    segs = clean([(0.0, 1.0, "a"), (2.0, 3.0, "b")], 10)
    assert slot(segs, 0, 10) == 2.0 and slot(segs, 1, 10) == 8.0


def test_text_over_the_cap_is_cut_at_the_last_whitespace():
    # catches: a word cut in half at the cap
    [seg] = clean([(0.0, 2.0, "word " * 400)], 10)
    assert len(seg.text) <= MAX_CHARS and seg.text.endswith(" word") and seg.text.count("wor") == seg.text.count("word")
