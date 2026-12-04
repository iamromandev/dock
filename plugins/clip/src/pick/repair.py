"""The model's moments made to fit: indices in range, 20 to 60 seconds long, no duplicates or overlaps, at most `count`."""

from dataclasses import replace

MIN_SECONDS = 20.0
MAX_SECONDS = 60.0


def fit(moment, segs):
    """`moment` with indices clamped and ordered and its span brought into MIN_SECONDS..MAX_SECONDS by whole segments,
    or None when that is not possible."""
    top = len(segs) - 1
    first, last = sorted((min(max(moment.first, 0), top), min(max(moment.last, 0), top)))

    def length():
        return segs[last].end - segs[first].start

    while length() < MIN_SECONDS:
        if last < top and segs[last + 1].end - segs[first].start <= MAX_SECONDS:
            last += 1
        elif first > 0 and segs[last].end - segs[first - 1].start <= MAX_SECONDS:
            first -= 1
        else:
            break
    while length() > MAX_SECONDS and last > first:
        last -= 1
    if not MIN_SECONDS <= length() <= MAX_SECONDS:
        return None
    return replace(moment, first=first, last=last)


def fix(moments, segs, duration, count):
    """The usable moments, at most `count`, sorted by start. Overlaps are resolved by rank: the better one stays."""
    if not segs:
        return []
    kept = []
    for moment in sorted(moments, key=lambda m: m.rank):
        fitted = fit(moment, segs)
        if fitted is None:
            continue
        if any(fitted.first <= k.last and k.first <= fitted.last for k in kept):  # also covers a repeat of (first, last)
            continue
        kept.append(fitted)
    return sorted(kept[:count], key=lambda m: m.first)
