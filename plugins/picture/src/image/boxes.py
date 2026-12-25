"""The boxes of a HEIC or AVIF file: what is in it besides the picture, and how its colours are described.

The bytes come from strangers. Every loop is bounded, and whatever doesn't add up is a ValueError."""

from collections import defaultdict
from dataclasses import dataclass

MOST = 500_000  # boxes, or parts of items; a real file has a few hundred
MOST_BLOCKS = 10_000_000  # bytes read of metadata that isn't the picture's own
ALPHA = (b"urn:mpeg:mpegB:cicp:systems:auxiliary:alpha", b"urn:mpeg:hevc:2015:auxid:1", b"urn:mpeg:avc:2015:auxid:1")

# The boxes that only say how the picture is stored. Any other can hold something of its own.
PLAIN_TOP = {b"ftyp", b"meta", b"mdat"}
PLAIN_META = {b"hdlr", b"pitm", b"iloc", b"iinf", b"iref", b"iprp", b"idat", b"dinf", b"grpl"}
PLAIN_PROPERTIES = {b"ispe", b"pixi", b"colr", b"irot", b"imir", b"clap", b"pasp", b"rloc", b"av1C", b"hvcC", b"lhvC",
                    b"auxC", b"clli", b"mdcv", b"cclv", b"amve", b"a1op", b"a1lx", b"lsel", b"oinf", b"tols"}


@dataclass(frozen=True)
class Others:
    """What is in the file besides its picture."""
    anything: bool
    blocks: list[tuple[bytes, bytes | None]]  # kind and content of EXIF and XMP that isn't the picture's own
    own: set[bytes]  # which of the two the picture has itself: b"Exif", b"mime"


def is_container(data):
    return data[4:8] == b"ftyp"


def _boxes(data, at=0, end=None):
    """(name, start, end) of the content of each box."""
    end = len(data) if end is None else end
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


class _Reader:
    """Numbers one after the other. Those of 0 bytes are 0."""

    def __init__(self, data, part):
        self.data, (self.at, self.end) = data, part

    def take(self, size):
        self.at += size
        if self.at > self.end:
            raise ValueError("too short")
        return int.from_bytes(self.data[self.at - size:self.at])


class _Items:
    """The pictures and blocks that the `meta` box lists, by their number."""

    def __init__(self, data):
        self.data = data
        meta = next(((start, end) for name, start, end in _boxes(data) if name == b"meta"), None)
        if meta is None:
            raise ValueError("no items")
        inside = list(_boxes(data, meta[0] + 4, meta[1]))
        self.parts = {name: (start, end) for name, start, end in inside}
        # room that isn't empty, or a box behind another of its name, which nobody looks at
        self.anything = any(name == b"free" and not _is_empty(data, start, end) for name, start, end in inside)
        self.anything |= len(self.parts) < sum(name != b"free" for name, _, _ in inside) + (b"free" in self.parts)
        reader = self._part(b"pitm")
        self.main = reader.take(4 if reader.take(4) >> 24 else 2)
        self.kinds = self._kinds()
        self.properties = self._properties()

    def _part(self, name):
        if name not in self.parts:
            raise ValueError("a part is missing")
        return _Reader(self.data, self.parts[name])

    def _kinds(self):
        reader, kinds = self._part(b"iinf"), {}
        reader.take(4 if reader.take(4) >> 24 else 2)
        for _, start, end in _boxes(self.data, reader.at, reader.end):
            entry = _Reader(self.data, (start, end))
            version = entry.take(4) >> 24
            if version not in (2, 3):
                raise ValueError("an old kind of list")
            number = entry.take(4 if version == 3 else 2)
            entry.take(2)
            kinds[number] = self.data[entry.at:entry.at + 4]
            if kinds[number] == b"mime" and b"\0application/rdf+xml\0" not in self.data[entry.at + 4:end] + b"\0":
                kinds[number] = b"other"
        return kinds

    def _properties(self):
        """Item -> its properties, each as (name, start, end)."""
        found, owned = [], defaultdict(list)
        listed = list(_boxes(self.data, *self.parts.get(b"iprp", (0, 0))))
        for name, start, end in listed:
            if name == b"ipco":
                found = list(_boxes(self.data, start, end))
        self.all_properties, self.every_property = found, {name for name, _, _ in found}
        for name, start, end in listed:
            if name != b"ipma":
                continue
            reader = _Reader(self.data, (start, end))
            head = reader.take(4)
            for _ in range(reader.take(4)):
                number = reader.take(4 if head >> 24 else 2)
                for _ in range(reader.take(1)):
                    index = reader.take(2) & 0x7FFF if head & 1 else reader.take(1) & 0x7F
                    if index > len(found):
                        raise ValueError("no such property")
                    if index:
                        owned[number].append(found[index - 1])
        return owned

    def links(self):
        """(kind, from, to) of every link between two items."""
        if b"iref" not in self.parts:
            return []
        reader, links = self._part(b"iref"), []
        size = 4 if reader.take(4) >> 24 else 2
        for name, start, end in _boxes(self.data, reader.at, reader.end):
            entry = _Reader(self.data, (start, end))
            source = entry.take(size)
            links += [(name, source, entry.take(size)) for _ in range(entry.take(2))]
        return links

    def is_alpha(self, number):
        return any(name == b"auxC" and self.data[start + 4:min(end, start + 68)].split(b"\0")[0] in ALPHA
                   for name, start, end in self.properties[number])

    def places(self):
        """Item -> where its content is, as (start, size) pairs, or None when that isn't in this file."""
        reader, places, count = self._part(b"iloc"), {}, 0
        version, sizes = reader.take(4) >> 24, reader.take(2)
        for _ in range(reader.take(4 if version == 2 else 2)):
            number = reader.take(4 if version == 2 else 2)
            method = reader.take(2) & 15 if version else 0
            reader.take(2)
            start = reader.take(sizes >> 4 & 15)
            if method == 1:
                start += self.parts.get(b"idat", (len(self.data), 0))[0]
            parts = []
            for _ in range(reader.take(2)):
                count += 1
                if count > MOST:
                    raise ValueError("too many parts")
                if version:
                    reader.take(sizes & 15)
                parts.append((start + reader.take(sizes >> 12), reader.take(sizes >> 8 & 15)))
            places[number] = parts if method < 2 else None
        return places


def _is_empty(data, start, end):
    return data.count(0, start, end) == max(end - start, 0)


def _is_unused(data, regions, places):
    """Whether there are bytes in the regions, (start, end) pairs, that aren't part of any item."""
    used = []  # the parts of all items, those that touch or overlap as one
    for start, stop in sorted((start, start + size if size else len(data)) for parts in places.values() for start, size in parts or []):
        if used and start <= used[-1][1]:
            used[-1][1] = max(used[-1][1], stop)
        else:
            used.append([start, stop])
    next_used = 0
    for at, end in sorted(regions):
        while next_used < len(used) and used[next_used][0] < end:
            start, stop = used[next_used]
            if not _is_empty(data, at, start):
                return True
            at = max(at, stop)
            if stop > end:  # it can reach into the next region
                break
            next_used += 1
        if not _is_empty(data, at, end):
            return True
    return False


def _more_at_the_top(data):
    at, metas = 0, 0
    try:
        for name, start, end in _boxes(data):
            metas += name == b"meta"
            if metas > 1:
                return True
            if name in (b"free", b"skip"):
                more = not _is_empty(data, start, end)
            else:  # a box without a size goes to the end, and nobody can say what is at its end
                more = name not in PLAIN_TOP or not any(data[at:at + 4])
            if more:
                return True
            at = end
    except ValueError:  # bytes after the last box
        return True
    return False


def others(data):
    """What there is besides the picture and its own EXIF and XMP. ValueError when it can't be told."""
    items = _Items(data)
    anything = items.anything or _more_at_the_top(data)
    anything |= bool(set(items.parts) - PLAIN_META - {b"free"} or items.every_property - PLAIN_PROPERTIES)
    links = dict.fromkeys(items.links())  # each once: a file can repeat one 65,535 times
    parts, own = defaultdict(set), {}
    for kind, source, to in links:
        if kind == b"dimg":  # the tiles of a picture
            parts[source].add(to)
        elif kind == b"auxl" and to == items.main and items.is_alpha(source):
            parts[items.main].add(source)
        elif kind == b"cdsc" and to == items.main and items.kinds.get(source) in (b"Exif", b"mime"):
            own.setdefault(items.kinds[source], source)
    seen, waiting = set(), [items.main]
    while waiting:
        number = waiting.pop()
        if number not in seen:
            seen.add(number)
            waiting += parts[number]
    rest = sorted(set(items.kinds) - seen - set(own.values()))
    blocks = [number for number in rest if items.kinds[number] in (b"Exif", b"mime")]
    places = items.places()
    contents = _contents(data, places, blocks)
    if not (anything or rest):
        regions = [(start, end) for name, start, end in _boxes(data) if name == b"mdat"]
        regions += [items.parts[b"idat"]] if b"idat" in items.parts else []
        anything = _is_unused(data, regions, places)
    return Others(anything or bool(rest), list(zip((items.kinds[number] for number in blocks), contents, strict=True)), set(own))


def _contents(data, places, numbers):
    left, contents = MOST_BLOCKS, []
    for number in numbers:
        parts = places.get(number)
        left -= sum(size for _, size in parts or [])
        fine = parts and left >= 0 and all(size and start + size <= len(data) for start, size in parts)
        contents.append(b"".join(data[start:start + size] for start, size in parts) if parts and fine else None)
    return contents


def colours(data):
    """(primaries, transfer) of the picture, as the standard H.273 numbers them, or None when nothing is said."""
    try:
        items = _Items(data)
    except ValueError:
        return None
    for name, start, end in items.properties[items.main]:
        if name == b"colr" and data[start:start + 4] == b"nclx" and end - start >= 8:
            return int.from_bytes(data[start + 4:start + 6]), int.from_bytes(data[start + 6:start + 8])
    return None


def is_halved(data):
    """Whether an AVIF file holds its colour at half the size (4:2:0)."""
    try:
        coded = [data[start + 2] for name, start, end in _Items(data).all_properties if name == b"av1C" and end - start > 2]
    except ValueError:
        return False
    return bool(coded) and all(flags & 0x0C == 0x0C for flags in coded)
