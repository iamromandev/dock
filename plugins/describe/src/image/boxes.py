"""The boxes of a HEIC file, as far as they tell a photo from a film.

The bytes come from strangers. The loop is bounded, and whatever doesn't add up is a ValueError."""

MOST = 500_000  # boxes; a real file has a few hundred


def _boxes(data):
    """(name, start, end) of the content of each box."""
    at, end = 0, len(data)
    for _ in range(MOST):
        if at == end:
            return
        size, name, start = int.from_bytes(data[at:at + 4]), data[at + 4:at + 8], at + 8
        if size == 1:
            size, start = int.from_bytes(data[start:start + 8]), start + 8
        elif size == 0:  # up to the end
            size = end - at
        if start > at + size or at + size > end:
            raise ValueError("no box")
        yield name, start, at + size
        at += size
    raise ValueError("too many boxes")


def is_film(data):
    """Whether the file has a track of pictures that follow each other in time."""
    try:
        return any(name == b"moov" for name, _, _ in _boxes(data))
    except ValueError:
        return False
