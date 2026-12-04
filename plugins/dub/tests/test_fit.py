"""audio.fit.plan: how much a spoken line is sped up and how far it overlaps the next one."""

import pytest

from audio import fit


@pytest.mark.parametrize(("speech", "speed", "overlap"), [(1.5, 1.0, 0.0), (2.6, 1.3, 0.0), (3.5, 1.4, 0.5)])
def test_speed_rises_to_fit_the_slot_then_caps_at_1_4_and_the_rest_overlaps(speech, speed, overlap):
    # Bug caught: a line that is not sped up, sped up past 1.4x, or whose overflow is not measured.
    plan = fit.plan(2.0, speech, 0.0)
    assert plan.speed == pytest.approx(speed)
    assert plan.overlap == pytest.approx(overlap)


def test_the_silence_after_the_line_absorbs_the_overflow():
    # Bug caught: the overflow overlapping the next line although there is silence before it.
    assert fit.plan(2.0, 3.5, 0.6).overlap == 0.0
    assert fit.plan(2.0, 3.5, 0.3).overlap == pytest.approx(0.2)
