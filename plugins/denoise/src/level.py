"""EBU R128 loudness with ffmpeg's loudnorm in two passes: the first measures, the second applies a linear gain."""

import json
import math

from plugkit.cancel import Failure

DEFAULT_LUFS = -16.0
MIN_LUFS, MAX_LUFS = -30.0, -5.0
TRUE_PEAK = -1.5
LRA = 11


class Measured:
    def __init__(self, input_i, input_tp, input_lra, input_thresh, offset):
        self.input_i, self.input_tp, self.input_lra = input_i, input_tp, input_lra
        self.input_thresh, self.offset = input_thresh, offset


def target(value):
    """The --lufs value as a float in -30..-5, DEFAULT_LUFS when None; else Failure."""
    if value is None:
        return DEFAULT_LUFS
    try:
        lufs = float(value) if not isinstance(value, bool) else math.nan
    except (TypeError, ValueError):
        lufs = math.nan
    if not MIN_LUFS <= lufs <= MAX_LUFS:
        raise Failure(f"--lufs must be a number from {MIN_LUFS:g} to {MAX_LUFS:g}", -32602)
    return lufs


def measure_filter(lufs):
    return f"loudnorm=I={lufs:g}:TP={TRUE_PEAK:g}:LRA={LRA}:print_format=json"


def block(text):
    """The last JSON object in ffmpeg's output, or Failure."""
    end = text.rfind("}")
    start = text.rfind("{", 0, end)
    try:
        data = json.loads(text[start : end + 1])
        if not isinstance(data, dict):
            raise ValueError
        return data
    except ValueError:
        raise Failure("denoise: ffmpeg gave no loudness measurement") from None


def number(data, key):
    try:
        return float(data[key])
    except (KeyError, TypeError, ValueError):
        raise Failure("denoise: ffmpeg gave a broken loudness measurement") from None


def parse(text):
    """Measured from the first pass's output; None when the audio is silent (loudness is -inf)."""
    data = block(text)
    values = [number(data, k) for k in ("input_i", "input_tp", "input_lra", "input_thresh", "target_offset")]
    if not all(math.isfinite(v) for v in values):
        return None
    return Measured(*values)


def output_loudness(text):
    """The integrated loudness the second pass reports for its output, in LUFS."""
    return number(block(text), "output_i")


def is_dynamic(text):
    """True when the second pass's report says loudnorm fell back to dynamic mode (the gain is not linear)."""
    try:
        return block(text).get("normalization_type") == "dynamic"
    except Failure:
        return False


def apply_filter(lufs, m):
    return (f"loudnorm=I={lufs:g}:TP={TRUE_PEAK:g}:LRA={LRA}:measured_I={m.input_i:g}:measured_TP={m.input_tp:g}"
            f":measured_LRA={m.input_lra:g}:measured_thresh={m.input_thresh:g}:offset={m.offset:g}"
            f":linear=true:print_format=json")
