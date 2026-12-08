"""Reading the loudnorm measurement and building the second pass."""

import pytest

import level
from plugkit.cancel import Failure

PASS1 = """[Parsed_loudnorm_0 @ 0x600]
{
\t"input_i" : "-27.61",
\t"input_tp" : "-4.47",
\t"input_lra" : "18.06",
\t"input_thresh" : "-39.20",
\t"output_i" : "-16.58",
\t"output_tp" : "-1.50",
\t"output_lra" : "14.40",
\t"output_thresh" : "-27.71",
\t"normalization_type" : "dynamic",
\t"target_offset" : "0.58"
}
"""
SILENT = PASS1.replace('"-27.61"', '"-inf"').replace('"-39.20"', '"-inf"')


def test_parse_reads_the_measurement_after_ffmpeg_chatter():
    m = level.parse("size=N/A time=00:00:03\n" + PASS1)
    assert (m.input_i, m.input_tp, m.input_lra, m.input_thresh, m.offset) == (-27.61, -4.47, 18.06, -39.20, 0.58)


def test_parse_of_silence_is_none():
    assert level.parse(SILENT) is None


def test_parse_of_text_without_json_is_a_failure():
    with pytest.raises(Failure):
        level.parse("nothing here")


def test_pass_two_filter_carries_target_and_measurements_and_linear():
    f = level.apply_filter(-14.0, level.parse(PASS1))
    for part in ("I=-14", "TP=-1.5", "LRA=11", "measured_I=-27.61", "measured_TP=-4.47", "measured_LRA=18.06",
                 "measured_thresh=-39.2", "offset=0.58", "linear=true"):
        assert part in f.split(":") or f"loudnorm={part}" in f.split(":")


def test_measure_filter_asks_for_json():
    assert level.measure_filter(-16.0).startswith("loudnorm=I=-16")
    assert "print_format=json" in level.measure_filter(-16.0)


def test_final_loudness_is_read_from_the_second_pass():
    assert level.output_loudness(PASS1) == -16.58


@pytest.mark.parametrize("value", [-30, -5, -16, "-14", -14.5])
def test_lufs_in_range_is_accepted(value):
    assert -30 <= level.target(value) <= -5


@pytest.mark.parametrize("value", [-40, -4, 0, "loud", True, float("nan")])
def test_lufs_out_of_range_is_refused(value):
    with pytest.raises(Failure):
        level.target(value)


def test_dynamic_mode_is_detected_in_the_second_pass():
    assert level.is_dynamic(PASS1)
    assert not level.is_dynamic(PASS1.replace('"dynamic"', '"linear"'))
    assert not level.is_dynamic("no json here")
