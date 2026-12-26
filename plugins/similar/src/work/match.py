"""Which photos show nearly the same picture: four measures that must all agree."""

import math
import os
from dataclasses import dataclass
from functools import cached_property

from work.child import Look


@dataclass(frozen=True)
class Photo:
    path: str  # the real path
    shown: str  # safe to print
    size: int  # of the file
    digest: bytes  # SHA-256 of the file
    look: Look

    @cached_property
    def bits(self):
        return int.from_bytes(self.look.bits)

    @cached_property
    def wave(self):
        """The gray values around their mean, scaled to length 1: the sum of products of two is their correlation.
        None if they are all the same."""
        mean = sum(self.look.gray) / len(self.look.gray)
        around = [value - mean for value in self.look.gray]
        length = math.sqrt(math.sumprod(around, around))
        return [value / length for value in around] if length else None

    @cached_property
    def luma(self):
        return self.look.tone[0::3]

    @cached_property
    def chroma(self):
        return self.look.tone[1::3] + self.look.tone[2::3]


@dataclass(frozen=True)
class Rule:
    bits: int  # differing bits, of 512
    gray: float  # 1 minus the correlation of the gray values
    chroma: float  # mean difference of the Cb and Cr values
    luma: float  # mean difference of the Y values


RULES = {"strict": Rule(102, 0.05, 3.5, 25), "normal": Rule(128, 0.10, 4.5, 30), "loose": Rule(163, 0.20, 8, 40)}


def _apart(a, b):
    """The mean difference of two rows of values."""
    return sum(abs(x - y) for x, y in zip(a, b, strict=True)) / len(a)


def alike(a, b, rule):
    """Whether two photos match at `rule`. Exact copies always do."""
    if a.digest == b.digest:
        return True
    if a.look.flat or b.look.flat:
        return False
    one, other = a.look.width * b.look.height, b.look.width * a.look.height  # the two shapes, in whole numbers
    if max(one, other) * 100 > min(one, other) * 103:
        return False
    if (a.bits ^ b.bits).bit_count() > rule.bits:  # first of the measures: the cheapest
        return False
    if a.wave is None or b.wave is None or 1 - math.sumprod(a.wave, b.wave) > rule.gray:
        return False
    return _apart(a.chroma, b.chroma) <= rule.chroma and _apart(a.luma, b.luma) <= rule.luma


def _best_first(photo):
    look = photo.look
    return -look.width * look.height, -look.sharp, look.taken is None, -photo.size, os.path.basename(photo.path), photo.path


def groups(photos, rule, check):
    """The groups of at least two photos, the suggested one first. The photos are taken best first: each one that is
    still free takes all free photos that match it, so every photo of a group matches the suggested one. Groups are in
    the order of the path of that one. `check` raises Cancelled."""
    free = sorted(photos, key=_best_first)
    found = []
    while free:
        check()
        best, rest, group = free[0], [], [free[0]]
        for photo in free[1:]:
            (group if alike(best, photo, rule) else rest).append(photo)
        if len(group) > 1:
            found.append(group)
        free = rest
    return sorted(found, key=lambda group: group[0].path)
