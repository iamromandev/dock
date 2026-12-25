"""What a file holds besides the picture: finding it and taking it out without re-saving.

The parsers work on bytes from strangers. They copy only the blocks on a list, so a block nobody thought of is
dropped, and each one goes over the data once.
"""

import re
import struct
import zlib
from dataclasses import dataclass, field

from PIL import ExifTags, Image

from image import boxes
from image.errors import Refused

MOST_BLOCKS = 500_000   # a real file has a few thousand; millions of empty ones would only cost time
MOST_TEXT = 1_000_000   # bytes read out of a compressed text chunk
TURN, MAKER_NOTE, DETAILS, PLACE = 0x0112, 0x927C, 0x8769, 0x8825   # EXIF tags, two of them for directories
SECOND = ExifTags.IFD.IFD1   # Pillow's name for the directory after the first one, which holds the preview


@dataclass
class _Found:
    """A file taken apart: what stays, what told the turn, and whether anything else was in it."""
    head: list[bytes] = field(default_factory=list)   # the kept blocks that go before the rotation mark
    body: list[bytes] = field(default_factory=list)
    exif: bytes | None = None
    xmp: bytes | None = None
    lost: bool = False   # something other than `exif` is dropped


def _need(fine):
    if not fine:
        raise Refused("damaged")


# --- JPEG

_FILL = re.compile(rb"\xff+")
_SCAN_END = re.compile(rb"\xff[^\x00\xd0-\xd7\xff]")   # one 0xFF only: `\xff+` here takes quadratic time
_FRAMES = {*range(0xC0, 0xD0)} - {0xC4, 0xC8, 0xCC}
_XMP_NAME = b"http://ns.adobe.com/xap/1.0/\0"


def _tables_fit(code, block):
    """Whether a table block is as long as the tables in it, with no room for anything else."""
    at = 0
    while at < len(block):
        if code == 0xDB:
            at += 129 if block[at] >> 4 else 65
        else:
            at += 17 + sum(block[at + 1:at + 17])
    return at == len(block)


def _segment_fits(code, block):
    if code in (0xDB, 0xC4):
        return _tables_fit(code, block)
    if code in _FRAMES:
        return len(block) >= 6 and len(block) == 6 + 3 * block[5]
    if code == 0xDA:
        return len(block) >= 1 and len(block) == 4 + 2 * block[0]
    if code == 0xCC:   # settings of arithmetic coding
        return len(block) % 2 == 0
    return len(block) == 2   # DRI and DNL


def _segment(code, block):
    return b"\xff" + bytes([code]) + (len(block) + 2).to_bytes(2) + block


def _read_jpeg(data):
    found, at, framed, scanned = _Found(), 2, False, False
    jfif, exifs, profile = b"", [], []
    for _ in range(MOST_BLOCKS):
        fill = _FILL.match(data, at)
        if fill is None or fill.end() >= len(data):
            raise Refused("damaged")
        code, at = data[fill.end()], fill.end() + 1
        if code == 0xD9:
            _need(framed and scanned)
            break
        if 0xD0 <= code <= 0xD7 or code == 0x01:   # markers without a length, which mean nothing here
            continue
        size = int.from_bytes(data[at:at + 2])
        _need(code not in (0x00, 0xD8) and size >= 2 and at + size <= len(data))
        block, at = data[at + 2:at + size], at + size
        if code in _FRAMES or code in (0xDB, 0xC4, 0xCC, 0xDA, 0xDD, 0xDC):
            _need(_segment_fits(code, block))
            found.body.append(_segment(code, block))
            framed = framed or code in _FRAMES
            if code == 0xDA:
                end = _SCAN_END.search(data, at)
                if end is None:
                    raise Refused("damaged")
                found.body.append(data[at:end.start()].rstrip(b"\xff"))
                at, scanned = end.start(), True
        elif scanned:   # after the first scan nothing of this counts any more, so it must not start to
            found.lost = True
        elif code == 0xE0 and block.startswith(b"JFIF\0") and len(block) >= 14 and not jfif:
            jfif = block[:12] + b"\0\0"   # without its thumbnail
            found.lost = found.lost or block != jfif
        elif code == 0xE1 and block.startswith(b"Exif\0\0"):
            exifs.append(block[6:])
        elif code == 0xE2 and block.startswith(b"ICC_PROFILE\0") and len(block) >= 14:
            profile.append(block)
        elif code == 0xEE and block.startswith(b"Adobe") and len(block) >= 12:   # tells how the colours are stored
            found.body.append(_segment(code, block[:12]))
            found.lost = found.lost or len(block) > 12
        else:
            found.lost = True
            if code == 0xE1 and block.startswith(_XMP_NAME):
                found.xmp = block[len(_XMP_NAME):]
    else:
        raise Refused("damaged")
    found.head = [b"\xff\xd8"] + ([_segment(0xE0, jfif)] if jfif else [])
    if {part[13] for part in profile} == {len(profile)} and len({part[12] for part in profile}) == len(profile):
        found.body[:0] = [_segment(0xE2, part) for part in profile]
    else:   # parts that don't make a profile
        found.lost = found.lost or bool(profile)
    found.exif = b"".join(exifs) if exifs else None   # a long one is spread over several segments
    found.lost = found.lost or at < len(data)
    return found


def _write_jpeg(found, exif):
    mark = [_segment(0xE1, b"Exif\0\0" + exif)] if exif else []
    return b"".join([*found.head, *mark, *found.body, b"\xff\xd9"])


# --- PNG

_PNG = b"\x89PNG\r\n\x1a\n"
_ANY = range(1 << 31)
_PNG_KEPT = {b"IHDR": [13], b"PLTE": range(3, 769, 3), b"tRNS": range(257), b"gAMA": [4], b"cHRM": [32], b"sRGB": [1],
             b"sBIT": [1, 2, 3, 4], b"bKGD": [1, 2, 6], b"pHYs": [9], b"cICP": [4], b"iCCP": _ANY, b"IDAT": _ANY}
# the chunks that stay, with the sizes they can have: a longer one has something else in it


def _chunk(name, block):
    return len(block).to_bytes(4) + name + block + zlib.crc32(name + block).to_bytes(4)


def _inflated(block):
    try:
        return zlib.decompressobj().decompress(block, MOST_TEXT)
    except zlib.error:
        return b""


def _old_exif(name, block):
    """The EXIF block that older tools write as hex digits in a text chunk, after three lines of heading."""
    text = block.split(b"\0", 1)[1]
    text = _inflated(text[1:]) if name == b"zTXt" else text[:MOST_TEXT]
    try:
        return bytes.fromhex(b"".join(text.split(b"\n")[3:]).decode("ascii"))
    except ValueError:
        return None


def _itxt(block):
    """The text of an iTXt chunk: name, whether it is compressed, how, language, translated name, text."""
    rest = block.split(b"\0", 1)[1]
    parts = rest[2:].split(b"\0", 2)
    if len(parts) < 3:
        return None
    return _inflated(parts[2]) if rest[0] else parts[2]


def _read_png(data):
    found, at, seen = _Found(), len(_PNG), set()
    exif = old = xmp = None
    for _ in range(MOST_BLOCKS):
        size, name = int.from_bytes(data[at:at + 4]), data[at + 4:at + 8]
        end = at + 12 + size
        _need(end <= len(data) and (name == b"IHDR") == (not seen))   # IHDR once, and first
        block = data[at + 8:end - 4]
        if name == b"IEND":
            found.lost = found.lost or size > 0 or end < len(data)
            break
        if name == b"fdAT" or (name == b"acTL" and int.from_bytes(block[:4]) > 1):
            raise Refused("frames")
        again = name in seen and name != b"IDAT"
        seen.add(name if name in _PNG_KEPT else b"")
        if name in _PNG_KEPT and size in _PNG_KEPT[name] and not again:
            found.body.append(data[at:end])
        else:
            _need(name not in (b"IHDR", b"PLTE", b"tRNS", b"IDAT"))   # without these the pixels change
            found.lost = found.lost or name != b"eXIf" or exif is not None
            if name == b"eXIf":   # the last one counts, as for Pillow
                exif = block
            # Only the last of each counts, and is read after the loop: a small one can hold a lot of text.
            if name in (b"tEXt", b"zTXt") and block.startswith(b"Raw profile type exif\0"):
                old = name, block
            elif name == b"iTXt" and block.startswith(b"XML:com.adobe.xmp\0"):
                xmp = block
        at = end
    else:
        raise Refused("damaged")
    _need(b"IDAT" in seen)
    found.head, found.body = [_PNG, found.body[0]], found.body[1:]
    found.exif = exif if exif is not None else _old_exif(*old) if old else None
    found.xmp = _itxt(xmp) if xmp else None
    return found


def _write_png(found, exif):
    mark = [_chunk(b"eXIf", exif)] if exif else []
    return b"".join([*found.head, *mark, *found.body, _chunk(b"IEND", b"")])


# --- WEBP

_WEBP_PROFILE, _WEBP_ALPHA, _WEBP_EXIF, _WEBP_ANIMATED = 0x20, 0x10, 0x08, 0x02   # flags in VP8X


def _read_webp(data):
    """`head` is the VP8X block, or empty for a file that has none and so can hold nothing but the picture."""
    end = 8 + int.from_bytes(data[4:8], "little")
    _need(end <= len(data))
    found, at, kept = _Found(lost=end < len(data)), 12, {}
    for _ in range(MOST_BLOCKS):
        if at == end:
            break
        size, name = int.from_bytes(data[at + 4:at + 8], "little"), data[at:at + 4]
        _need(at + 8 + size <= end)
        block = data[at + 8:at + 8 + size]
        if name in (b"ANIM", b"ANMF") or (name == b"VP8X" and block[:1] and block[0] & _WEBP_ANIMATED):
            raise Refused("frames")
        pictured = b"VP8 " in kept or b"VP8L" in kept
        if name == b"VP8X" and at == 12:
            _need(size == 10)
            found.head = [block]
        elif name in (b"ICCP", b"ALPH", b"VP8 ", b"VP8L") and name not in kept and not pictured:
            kept[name] = block
        elif name == b"EXIF" and found.head and found.exif is None:
            found.exif = block
        else:
            found.lost = True
            if name == b"XMP " and found.head and found.xmp is None:
                found.xmp = block
        at = min(at + 8 + size + size % 2, end)   # some tools leave out the last filler byte
    else:
        raise Refused("damaged")
    _need(b"VP8 " in kept or b"VP8L" in kept)
    if found.head:
        flags = found.head[0][0] & _WEBP_ALPHA | (_WEBP_PROFILE if b"ICCP" in kept else 0)
        found.head = [bytes([flags, 0, 0, 0]) + found.head[0][4:]]
    found.body = [_riff_chunk(name, block) for name, block in kept.items()]
    return found


def _riff_chunk(name, block):
    return name + len(block).to_bytes(4, "little") + block + bytes(len(block) % 2)


def _write_webp(found, exif):
    chunks = list(found.body)
    if found.head:
        top = found.head[0]
        chunks.insert(0, _riff_chunk(b"VP8X", bytes([top[0] | (_WEBP_EXIF if exif else 0)]) + top[1:]))
        if exif:
            chunks.append(_riff_chunk(b"EXIF", exif))
    return b"".join([b"RIFF", (4 + sum(map(len, chunks))).to_bytes(4, "little"), b"WEBP", *chunks])


# --- the turn

def _bare(exif):
    return re.sub(rb"\A(?:Exif\0\0){1,2}", b"", exif)   # some tools write the name twice; Pillow takes off as many


def _turn_block(mark):
    """An EXIF block that holds the rotation mark and nothing else."""
    return b"II*\0" + struct.pack("<IHHHIHHI", 8, 1, TURN, 3, 1, mark, 0, 0)


def _turns(exif):
    """The rotation mark of an EXIF block, or None, and whether the block holds nothing else."""
    order = {b"II": "<", b"MM": ">"}.get(exif[:2])
    if order is None or len(exif) < 10:
        return None, not exif
    start = struct.unpack_from(order + "I", exif, 4)[0]
    if start + 2 > len(exif):
        return None, False
    count, mark = struct.unpack_from(order + "H", exif, start)[0], None
    for at in range(start + 2, min(start + 2 + 12 * count, len(exif) - 11), 12):
        tag, kind, number = struct.unpack_from(order + "HHI", exif, at)
        if tag == TURN and number == 1 and kind in (1, 3, 4):
            mark = struct.unpack_from(order + {1: "B", 3: "H", 4: "I"}[kind], exif, at + 8)[0]
    return mark, mark is not None and count == 1 and start == 8 and len(exif) <= len(_turn_block(1))


def _mark(found):
    """The turn as Pillow sees it, so that the picture looks the same: XMP counts when EXIF doesn't tell."""
    mark = _turns(_bare(found.exif))[0] if found.exif else None
    if mark is None and found.xmp and (told := re.search(rb'tiff:Orientation(?:="|>)([0-9])', found.xmp)):
        mark = int(told[1])
    return mark if mark in range(2, 9) else 1


# --- what the other modules use

def _format(data):
    if data.startswith(b"\xff\xd8"):
        return _read_jpeg, _write_jpeg
    if data.startswith(_PNG):
        return _read_png, _write_png
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return _read_webp, _write_webp
    return None


def strip(data: bytes, mark: int | None = None) -> bytes:
    """The same JPEG, PNG or WEBP picture, not re-saved, with only its colour profile and its turn.

    Refused with `damaged`, `frames` for an animation, or `strip` for any other format. The caller decodes the
    result once: whether the picture data itself is sound isn't checked here. `mark` is the turn if the caller knows it.
    """
    kind = _format(data)
    if kind is None:
        raise Refused("strip")
    read, write = kind
    found = read(data)
    mark = mark or _mark(found)
    return write(found, _turn_block(mark) if mark != 1 else None)


# Tags that only say how the picture is stored: sizes, strips, tiles, colours, resolution, the colour profile.
_PLAIN = {TURN, 254, 255, 256, 257, 258, 259, 262, 263, 266, 273, 277, 278, 279, 280, 281, 282, 283, 284, 290, 291, 292,
          293, 296, 297, 301, 317, 318, 319, 320, 322, 323, 324, 325, 332, 334, 338, 339, 340, 341, 347, 512, 513, 514,
          515, 517, 518, 519, 520, 521, 529, 530, 531, 532, 34675}
_PLAIN_DETAILS = {0x9000, 0x9101, 0xA000, 0xA001, 0xA002, 0xA003}   # versions, colour space, sizes


def _directory(exif, tag):
    """One of the directories inside an EXIF block, or None when it can't be read."""
    try:
        return exif.get_ifd(tag)
    except MemoryError:
        raise
    except Exception:   # Pillow reads a stranger's offsets and types here, and any error can come out
        return None


def holds_hidden(data: bytes, exif: Image.Exif, xmp: bytes | None) -> bool:
    """Whether there is more in the file than the picture, its profile and its turn.

    A file that can't be taken apart counts as holding something: nobody can say that it doesn't.
    """
    kind = _format(data)
    if kind:
        try:
            found = kind[0](data)
        except Refused:
            return True
        return found.lost or (found.exif is not None and not _turns(_bare(found.exif))[1])
    if boxes.is_container(data):
        try:
            others = boxes.others(data)
        except ValueError:
            return True
        if others.anything or (b"Exif" in others.own and not exif) or (b"mime" in others.own and not xmp):
            return True   # the last two: a block that is there, but could not be read
    if xmp or set(exif) - _PLAIN - {DETAILS}:
        return True
    details = _directory(exif, DETAILS)
    return details is None or bool(set(details) - _PLAIN_DETAILS) or _directory(exif, SECOND) != {}


_MAP_PLACES = {33922, 34264}   # in a GeoTIFF: where on the map the pixels are


def holds_location(exif: Image.Exif, xmp: bytes | None, data: bytes = b"") -> bool:
    """Whether a latitude or a longitude is there, or may be. What it is never leaves this function. `data` is the whole
    file, in which a HEIC or AVIF can hold more pictures with a place of their own."""
    place = _directory(exif, PLACE)
    if place is None or 2 in place or 4 in place or _MAP_PLACES & set(exif):
        return True
    plain = (xmp or b"").replace(b"\0", b"")   # XMP may be UTF-16
    if b"GPSLatitude" in plain or b"GPSLongitude" in plain:
        return True
    if not boxes.is_container(data):
        return False
    try:
        return any(_block_holds_location(kind, block) for kind, block in boxes.others(data).blocks)
    except ValueError:
        return True


def _block_holds_location(kind, block):
    if block is None:
        return True
    if kind == b"mime":
        return holds_location(Image.Exif(), block)
    exif = Image.Exif()
    try:
        exif.load(b"Exif\0\0" + block[4 + int.from_bytes(block[:4]):])
        return holds_location(exif, None)
    except MemoryError:
        raise
    except Exception:   # as in _directory
        return True


# What `--keep-metadata` keeps, also by list: a TIFF's own tags describe the old file, and private ones can hold previews.
_KEPT = {269, 270, 271, 272, 282, 283, 296, 305, 306, 315, 316, 0x4746, 0x4749, 33432, *range(0x9C9B, 0x9CA0)}
_KEPT_DETAILS = {0x829A, 0x829D, 0x8822, 0x8824, 0x8827, *range(0x8830, 0x8836), *range(0x9000, 0x9293),
                 *range(0x9400, 0x9406), *range(0xA000, 0xA501)} - {MAKER_NOTE, 0xA005}
_KEPT_PLACE = set(range(32))


def _writable(tag, value, directory=None):
    probe = Image.Exif()
    probe[directory or tag] = {tag: value} if directory else value
    try:
        probe.tobytes()
    except MemoryError:
        raise
    except Exception:   # a value of the wrong type for its tag: Pillow raises whatever comes up
        return False
    return True


def kept_exif(exif: Image.Exif, size: tuple[int, int]) -> bytes | None:
    """The EXIF block for a new image of this size: no turn, maker note or preview. None when nothing is left."""
    new = Image.Exif()
    for tag in sorted(_KEPT & set(exif)):
        try:
            value = exif[tag]
        except MemoryError:
            raise
        except Exception:   # as in _directory
            continue
        if _writable(tag, value):
            new[tag] = value
    for directory, allowed in ((DETAILS, _KEPT_DETAILS), (PLACE, _KEPT_PLACE)):
        values = dict(_directory(exif, directory) or {})
        if directory == DETAILS:
            values.update({tag: side for tag, side in zip((0xA002, 0xA003), size, strict=True) if tag in values})
        values = {tag: value for tag, value in values.items() if tag in allowed and _writable(tag, value, directory)}
        if values:
            new[directory] = values
    return new.tobytes() if len(new) else None


_PICTURES = (b"Thumbnails", b"GImg:image", b"GImage:Data", b"GDepth:Data")   # names of pictures inside XMP


def kept_xmp(xmp: bytes | None) -> bytes | None:
    """The XMP for a new image, with its turn reset. None when there is none, or it can't be kept: it holds a picture."""
    xmp = (xmp or b"").rstrip(b"\0")   # some tools end it like a string in C
    if not xmp or b"\0" in xmp or any(name in xmp for name in _PICTURES):   # UTF-16 can't be searched for them or a turn
        return None
    return re.sub(rb"""(:Orientation\s*(?:=\s*["']|>)\s*)\d+""", rb"\g<1>1", xmp)
