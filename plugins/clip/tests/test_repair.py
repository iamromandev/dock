"""pick.repair: the model's moments made to fit 20 to 60 seconds on segment boundaries."""

import pytest

from pick.ask import Moment
from pick.repair import fix
from text.segments import Seg


def uniform(n, length=10.0):
    return [Seg(i + 1, i * length, (i + 1) * length, "x") for i in range(n)]


def m(first, last, rank=0):
    return Moment(first, last, "t", "r", rank)


def span(moment, segs):
    return segs[moment.last].end - segs[moment.first].start


def test_a_moment_under_20_seconds_is_extended_by_the_next_segments():
    # Bug caught: a 15 s moment kept as it is, or extended past 60 s.
    segs = [Seg(1, 0, 5, "x"), Seg(2, 5, 15, "x"), Seg(3, 15, 22, "x"), Seg(4, 22, 40, "x")]
    [got] = fix([m(0, 1)], segs, 40.0, 3)
    assert (got.first, got.last) == (0, 2)


def test_a_short_moment_at_the_end_is_extended_backwards():
    # Bug caught: nothing to extend forward at the end of the video, so the moment is dropped or kept short.
    segs = uniform(6, 4.0)
    [got] = fix([m(5, 5)], segs, 24.0, 3)
    assert span(got, segs) >= 20 and got.last == 5


def test_a_moment_over_60_seconds_loses_its_last_segments():
    # Bug caught: a 75 s moment kept, or trimmed below 20 s.
    segs = [Seg(i + 1, i * 15.0, (i + 1) * 15.0, "x") for i in range(5)]
    [got] = fix([m(0, 4)], segs, 75.0, 3)
    assert (got.first, got.last) == (0, 3)


def test_a_moment_that_cannot_fit_is_dropped():
    # Bug caught: a single 90 s segment, or a 10 s video, producing an out-of-range clip.
    assert fix([m(0, 0)], [Seg(1, 0, 90, "x")], 90.0, 3) == []
    assert fix([m(0, 0)], uniform(1), 10.0, 3) == []


def test_overlapping_moments_keep_the_higher_rank():
    # Bug caught: the earlier moment winning instead of the better one, or both being kept.
    segs = uniform(10)
    got = fix([m(0, 2, rank=1), m(2, 4, rank=0)], segs, 100.0, 3)
    assert [(x.first, x.last) for x in got] == [(2, 4)]


def test_more_than_count_are_cut_by_rank_and_returned_in_video_order():
    # Bug caught: keeping the first moments in time rather than the best, or leaving them in rank order.
    segs = uniform(30)
    moments = [m(20, 22, rank=0), m(0, 2, rank=1), m(10, 12, rank=2), m(5, 7, rank=3)]
    got = fix(moments, segs, 300.0, 3)
    assert [(x.first, x.rank) for x in got] == [(0, 1), (10, 2), (20, 0)]


def test_duplicates_are_removed():
    # Bug caught: the same moment cut twice.
    got = fix([m(0, 2, rank=0), m(0, 2, rank=1)], uniform(10), 100.0, 3)
    assert len(got) == 1 and got[0].rank == 0


@pytest.mark.parametrize(("moment", "expected"), [(m(-4, 2), (0, 2)), (m(1, 99), (1, 6)), (m(4, 2), (2, 4))])
def test_indices_are_clamped_and_swapped(moment, expected):
    # Bug caught: an IndexError on a bad index, or a moment that runs backwards.
    got = fix([moment], uniform(7), 70.0, 3)
    assert [(x.first, x.last) for x in got] == [expected]


def test_growing_forward_past_60_seconds_grows_backwards_instead_and_gives_up_only_when_neither_fits():
    # Bug caught: a 12 s moment followed by a 55 s segment dropped although the segment before it makes 22 s.
    segs = [Seg(1, 0, 15, "x"), Seg(2, 15, 25, "x"), Seg(3, 25, 37, "x"), Seg(4, 37, 92, "x")]
    [got] = fix([m(2, 2)], segs, 92.0, 3)
    assert (got.first, got.last) == (1, 2)
    boxed = [Seg(1, 0, 58, "x"), Seg(2, 58, 63, "x"), Seg(3, 63, 121, "x")]
    assert fix([m(1, 1)], boxed, 121.0, 3) == []
