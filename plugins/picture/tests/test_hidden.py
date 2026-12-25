"""Hidden data: finding it, taking it out without re-saving, and what `--keep-metadata` writes."""

import io
import os
import struct
import time
import zlib
from unittest import mock

import pillow_heif
import pytest
from PIL import ExifTags, Image, ImageCms, ImageOps, PngImagePlugin, TiffImagePlugin

from image import boxes, hidden, load
from image.errors import Refused
from work import picture

pillow_heif.register_heif_opener()

PROFILE = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
DATE, SERIAL, MAKER = b"2031:07:19 11:22:33", b"SERIAL-8842", b"MAKER-7731"
LATITUDE = struct.pack(">II", 48123457, 1000003)  # as it stands in a big-endian EXIF block
XMP = (b'<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:Description tiff:Orientation="6" exif:GPSLatitude="48,7.4N" '
       b'note="XMP-5512"/></x:xmpmeta>')
PREVIEW = b"\xff\xd8PREVIEW-3307\xff\xd9"
PLANTED = [DATE, SERIAL, MAKER, LATITUDE, b"XMP-5512", b"PREVIEW-3307", b"IPTC-9914", b"COMMENT-4471", b"AFTER-6620"]
NO_EXIF = Image.Exif()


def photo(size=(64, 48), mode="RGB"):
    return Image.frombytes(mode, size, os.urandom(size[0] * size[1] * len(mode)))


def saved(image, format, **options):
    out = io.BytesIO()
    image.save(out, format, **options)
    return out.getvalue()


def exif_with(mark=None, date=False, location=False):
    exif = Image.Exif()
    if mark:
        exif[0x0112] = mark
    if date:
        exif[0x0132] = DATE.decode()
        exif[0x8769] = {0x9003: DATE.decode(), 0xA431: SERIAL.decode(), 0x927C: MAKER, 0xA002: 64, 0xA003: 48}
    if location:
        exif[0x8825] = {1: "N", 2: (48123457 / 1000003, 1.0, 2.0), 3: "E", 4: (1.0, 2.0, 3.0)}
    return exif


def moved(data, by):
    """A HEIC or AVIF file, not whole yet, that says its pictures are `by` bytes further on."""
    out, at = bytearray(data), data.index(b"iloc") + 4
    assert data[at + 4] == 0x44 and data[at + 5] >> 4 in (0, 4)
    version, base = data[at], data[at + 5] >> 4
    count, at = int.from_bytes(data[at + 6:at + 8]), at + 8
    for _ in range(count):
        at += 4 + 2 * bool(version) + base
        for _ in range(int.from_bytes(data[at:at + 2])):
            out[at + 2:at + 6] = struct.pack(">I", int.from_bytes(data[at + 2:at + 6]) + by)
            at += 8
        at += 2
    return bytes(out)


def inside_meta(data, box):
    """A HEIC or AVIF file with one more box in its `meta`."""
    out, start = moved(data, len(box)), data.index(b"meta") - 4
    size = int.from_bytes(data[start:start + 4])
    return out[:start] + struct.pack(">I", size + len(box)) + out[start + 4:start + size] + box + out[start + size:]


def many_links(data):
    """An AVIF file whose alpha is said to be that over and over, in a property of 1 MB."""
    def box(name, content):
        return struct.pack(">I", 8 + len(content)) + name + content

    out = bytearray(data)
    for name, new in ((b"auxC", box(b"auxC", bytes(4) + b"x" * 1_000_000)),
                      (b"iref", box(b"iref", bytes(4) + box(b"auxl", b"\0\2\xff\xff" + b"\0\1" * 65535)))):
        at = out.index(name) - 4
        old = int.from_bytes(out[at:at + 4])
        out[at:at + old] = new
        for around in (b"meta", b"iprp", b"ipco") if name == b"auxC" else (b"meta",):
            start = out.index(around) - 4
            out[start:start + 4] = struct.pack(">I", int.from_bytes(out[start:start + 4]) + len(new) - old)
    return bytes(out)


def directory(at, entries, after=0):
    """One EXIF directory that starts at `at`; a value over 4 bytes goes behind it."""
    head, tail, room = struct.pack(">H", len(entries)), b"", at + 2 + 12 * len(entries) + 4
    for tag, kind, count, value in entries:
        if len(value) > 4:
            value, tail = struct.pack(">I", room + len(tail)), tail + value
        head += struct.pack(">HHI", tag, kind, count) + value.ljust(4, b"\0")
    return head + struct.pack(">I", after) + tail


def full_exif(mark=6):
    """An EXIF block with a date, a serial number, a maker note, a location and a preview, which Pillow never writes."""
    def at(offset):
        return struct.pack(">I", offset)

    details = [(0x9003, 2, 20, DATE + b"\0"), (0x927C, 7, len(MAKER), MAKER), (0xA002, 4, 1, at(64)), (0xA003, 4, 1, at(48)),
               (0xA431, 2, len(SERIAL) + 1, SERIAL + b"\0")]
    block = b"MM\0*" + at(8)
    block += directory(8, [(0x0112, 3, 1, struct.pack(">H", mark)), (0x0132, 2, 20, DATE + b"\0"), (0x8769, 4, 1, at(100)),
                           (0x8825, 4, 1, at(300))], after=400)
    block = block.ljust(100, b"\0") + directory(100, details)
    block = block.ljust(300, b"\0") + directory(300, [(2, 5, 1, LATITUDE)])
    block = block.ljust(400, b"\0") + directory(400, [(0x0201, 4, 1, at(450)), (0x0202, 4, 1, at(len(PREVIEW)))])
    return block.ljust(450, b"\0") + PREVIEW


def segment(code, payload):
    return b"\xff" + bytes([code]) + struct.pack(">H", len(payload) + 2) + payload


def chunk(name, payload):
    return struct.pack(">I", len(payload)) + name + payload + struct.pack(">I", zlib.crc32(name + payload))


def riff(*chunks):
    body = b"WEBP" + b"".join(name + struct.pack("<I", len(p)) + p + bytes(len(p) % 2) for name, p in chunks)
    return b"RIFF" + struct.pack("<I", len(body)) + body


def full_jpeg(**options):
    data = saved(photo(), "JPEG", exif=b"Exif\0\0" + full_exif(), xmp=XMP, icc_profile=PROFILE, comment=b"COMMENT-4471",
                 quality=90, **options)
    iptc = segment(0xED, b"Photoshop 3.0\x008BIM\x04\x04\0\0\0\0\0\x0aIPTC-9914 ")
    return data[:2] + iptc + data[2:] + b"AFTER-6620"


def full_png():
    info = PngImagePlugin.PngInfo()
    info.add_text("Comment", "COMMENT-4471")
    info.add_itxt("XML:com.adobe.xmp", XMP.decode())
    data = saved(photo(mode="RGBA"), "PNG", exif=full_exif(), icc_profile=PROFILE, pnginfo=info)
    return data[:33] + chunk(b"prVt", b"IPTC-9914") + data[33:] + b"AFTER-6620"


def full_webp():
    data = saved(photo(mode="RGBA"), "WEBP", lossless=True, exif=full_exif(), icc_profile=PROFILE, xmp=XMP)
    data += b"IPTC" + struct.pack("<I", 21) + b"IPTC-9914COMMENT-4471\0"
    return data[:4] + struct.pack("<I", len(data) - 8) + data[8:] + b"AFTER-6620"


def refusal(data):
    with pytest.raises(Refused) as caught:
        hidden.strip(data)
    return caught.value.code


def upright(data):
    with Image.open(io.BytesIO(data)) as image:
        image.load()
        turned = ImageOps.exif_transpose(image)
        return turned.size, turned.tobytes()


FULL = {"jpeg": full_jpeg, "progressive": lambda: full_jpeg(progressive=True), "png": full_png, "webp": full_webp}


@pytest.mark.parametrize("kind", FULL)
def test_strip_removes_every_planted_value_and_nothing_else(kind):  # a block that is copied through, or a lost profile or turn
    data = FULL[kind]()
    exif = Image.open(io.BytesIO(data)).getexif()
    assert (exif[0x0112], exif.get_ifd(0x8769)[0xA431]) == (6, SERIAL.decode())  # the test's own block is readable
    assert exif.get_ifd(ExifTags.IFD.IFD1)[0x0202] == len(PREVIEW)
    clean = hidden.strip(data)
    assert [value for value in PLANTED if value not in data] == []
    assert [value for value in PLANTED if value in clean] == []
    before, after = Image.open(io.BytesIO(data)), Image.open(io.BytesIO(clean))
    assert (after.format, after.size, after.tobytes()) == (before.format, before.size, before.tobytes())
    assert after.info["icc_profile"] == PROFILE
    assert dict(after.getexif()) == {0x0112: 6}
    assert upright(clean) == upright(data)
    assert (hidden.holds_hidden(data, NO_EXIF, None), hidden.holds_hidden(clean, NO_EXIF, None)) == (True, False)
    assert hidden.strip(clean) == clean


def test_other_formats_and_animations_are_refused():  # an animation cut to one frame, or a HEIC called damaged
    frames = {"save_all": True, "append_images": [photo()]}
    for format in ("TIFF", "HEIF", "AVIF", "GIF"):
        assert refusal(saved(photo(), format)) == "strip"
    assert refusal(b"") == refusal(b"not an image") == "strip"
    for format in ("PNG", "WEBP"):
        assert refusal(saved(photo(), format, **frames)) == "frames"


def test_only_the_first_picture_of_a_jpeg_with_several_is_kept():  # the second one holds its own location
    data = saved(photo(), "MPO", save_all=True, append_images=[photo()])
    stripped = hidden.strip(data)
    clean = Image.open(io.BytesIO(stripped))
    assert (clean.format, b"MPF" in stripped) == ("JPEG", False)
    assert clean.tobytes() == Image.open(io.BytesIO(data)).tobytes()


def test_cut_off_and_malformed_files_are_damaged():  # an IndexError or struct.error, or a read past the end
    for make in FULL.values():
        data = make().removesuffix(b"AFTER-6620")
        for end in [*range(16, 700), *range(700, len(data), 97), len(data) - 1]:
            assert refusal(data[:end]) == "damaged", end
        for at in range(12, 700):  # any byte wrong: refused with a code, or read, never another error
            try:
                hidden.strip(data[:at] + b"\xff" + data[at + 1:])
            except Refused as why:
                assert why.code in ("damaged", "frames")
    assert refusal(b"\xff\xd8" + segment(0xDB, b"\0" * 70) + b"\xff\xd9") == "damaged"  # a table with bytes too many
    assert refusal(b"\xff\xd8\xff\xe0\0\x01") == "damaged"  # a length smaller than its own two bytes
    assert refusal(b"\xff\xd8\xff\xd9") == "damaged"  # no picture at all


def test_hostile_files_are_read_in_seconds():  # quadratic time over runs of 0xFF or over many tiny blocks
    size = 40_000_000
    jpeg = saved(photo(), "JPEG")
    scan = jpeg[:-2]
    started = time.monotonic()
    for data in (scan + b"\xff" * size, scan + b"\xff\x00" * (size // 2), jpeg[:2] + b"\xff" * size,
                 jpeg[:2] + segment(0xFE, b"") * (size // 4), scan + b"\xff\xdd\0\x04\0\0" * (size // 6),
                 saved(photo(), "PNG")[:33] + chunk(b"IDAT", b"") * (size // 12),
                 b"RIFF" + struct.pack("<I", 4 + size) + b"WEBP" + b"junk\0\0\0\0" * (size // 8)):
        assert refusal(data) == "damaged"
    bomb = chunk(b"zTXt", b"Raw profile type exif\0\0" + zlib.compress(bytes(50_000_000)))
    png = saved(photo(), "PNG")
    hidden.strip(png[:33] + bomb * 400 + png[33:])
    hidden.strip(png[:33] + chunk(b"eXIf", b"Exif\0\0" * (size // 6)) + png[33:])
    assert boxes.others(many_links(saved(photo(mode="RGBA"), "AVIF"))).anything
    assert time.monotonic() - started < 15


def test_nothing_rides_along_in_a_block_that_is_kept():  # copying an allowed block whole, with its spare room
    jpeg, png, webp = saved(photo(), "JPEG"), saved(photo(), "PNG"), saved(photo(), "WEBP", icc_profile=PROFILE)
    jfif = b"JFIF\0\x01\x01\x01\0\x48\0\x48\x01\x01"
    cases = [
        jpeg[:2] + segment(0xE0, jfif + b"RIDER") + segment(0xEE, b"Adobe\0\x64\0\0\0\0\x01RIDER") + jpeg[20:],
        jpeg[:2] + segment(0xE2, b"ICC_PROFILE\0\x07\x09RIDER") + segment(0xE0, b"JFXX\0RIDER") + jpeg[2:],
        png[:33] + chunk(b"gAMA", b"\0\0\xb1\x8fRIDER") + chunk(b"pHYs", b"\0\0\0\1\0\0\0\1\0RIDER") + png[33:-12] + chunk(b"IEND", b"RIDER"),
        png[:33] + chunk(b"pHYs", b"\0\0\0\1\0\0\0\1\0") + chunk(b"pHYs", b"RIDER\0\0\0\0") + png[33:],
        webp[:21] + b"\xaa\xbb\xcc" + webp[24:-8] + webp[-8:] + b"RIDER",
        riff((b"VP8 ", saved(photo(), "WEBP")[20:]), (b"VP8 ", b"RIDER")),
    ]
    for number, data in enumerate(cases):
        clean = hidden.strip(data)
        assert not any(value in clean for value in (b"RIDER", b"\xaa\xbb\xcc")), number
        assert Image.open(io.BytesIO(clean)).convert("RGB").tobytes() == Image.open(io.BytesIO(data)).convert("RGB").tobytes()


def test_a_turn_told_only_by_xmp_or_an_old_text_chunk_is_kept():  # the picture lies on its side once those are gone
    info, raw = PngImagePlugin.PngInfo(), exif_with(8).tobytes()
    info.add_text("Raw profile type exif", f"\nexif\n{len(raw):8}\n{raw.hex()}\n", zip=True)
    itxt = PngImagePlugin.PngInfo()
    itxt.add_itxt("XML:com.adobe.xmp", XMP.decode(), zip=True)
    for data, mark in ((saved(photo(), "JPEG", xmp=XMP), 6), (saved(photo(), "WEBP", xmp=XMP), 6),
                       (saved(photo(), "PNG", pnginfo=info), 8), (saved(photo(), "PNG", pnginfo=itxt), 6)):
        clean = hidden.strip(data)
        assert b"XMP-5512" not in clean and b"Raw profile" not in clean and b"adobe" not in clean
        assert dict(Image.open(io.BytesIO(clean)).getexif()) == {0x0112: mark}
        assert upright(clean) == upright(data)

    # The odd places: whatever `convert` makes of them, `strip` has to give the same picture.
    def turned(mark):
        return exif_with(mark).tobytes().removeprefix(b"Exif\0\0")

    jpeg, png = saved(photo(), "JPEG", quality=95, progressive=True, xmp=XMP), saved(photo(), "PNG")
    second = jpeg.index(b"\xff\xda", jpeg.index(b"\xff\xda") + 2)
    adobe, late = segment(0xEE, b"Adobe\0\x64\0\0\0\0\0"), segment(0xE1, b"Exif\0\0" + turned(3))
    cases = {
        "two eXIf chunks": png[:33] + chunk(b"eXIf", turned(3)) + chunk(b"eXIf", turned(6)) + png[33:],
        "a text chunk": png[:33] + chunk(b"tEXt", b"XML:com.adobe.xmp\0" + XMP) + png[33:],
        "a broken EXIF block next to XMP": jpeg[:2] + segment(0xE1, b"Exif\0\0nonsense that is no header") + jpeg[2:],
        "between two scans": jpeg[:second] + adobe + late + jpeg[second:],
    }
    for name, data in cases.items():
        clean, _, size, _ = picture.strip(io.BytesIO(data), None)
        wanted, got = load.read(io.BytesIO(data)).img, load.read(io.BytesIO(clean)).img
        assert (size, got.size, got.tobytes()) == (wanted.size, wanted.size, wanted.tobytes()), name
        assert b"XMP-5512" not in clean, name
    with mock.patch.object(hidden, "strip", return_value=png), pytest.raises(Refused) as caught:
        picture.strip(io.BytesIO(saved(photo(), "PNG")), None)  # another picture
    assert caught.value.code == "strip"


def test_hidden_data_is_found_in_the_other_formats():  # a plain TIFF called hidden because of its own tags, or a date missed
    def holds(format, exif, xmp=None):
        data = saved(photo(), format, exif=exif)
        return hidden.holds_hidden(data, Image.open(io.BytesIO(data)).getexif(), xmp)

    preview = b"Exif\0\0MM\0*" + struct.pack(">I", 8) + directory(8, [(0x0112, 3, 1, b"\0\x06")], after=26)
    preview += directory(26, [(0x0201, 4, 1, struct.pack(">I", 44)), (0x0202, 4, 1, b"\0\0\0\x10")]) + PREVIEW
    for format in ("TIFF", "HEIF", "AVIF"):
        assert not holds(format, exif_with(6).tobytes()), format
        assert holds(format, exif_with(6, date=True).tobytes()), format
        assert holds(format, exif_with(location=True).tobytes()), format
        assert holds(format, exif_with().tobytes(), XMP), format
    assert holds("HEIF", preview)  # Pillow leaves it out of the other two when it saves them
    sizes = exif_with()
    sizes[0x8769] = {0xA001: 1, 0xA002: 64, 0xA003: 48}
    assert not holds("HEIF", sizes.tobytes())

    def told(data):
        """What `info` says: (whether there is a location, whether there is hidden data)."""
        answer = picture.info(io.BytesIO(data))
        return answer["location"], answer["hidden"]

    for tag, kind, value, expected in (
        (33922, 12, (0.0, 0.0, 0.0, 14.5, 48.1, 0.0), (True, True)), (34264, 12, (1.0,) * 16, (True, True)),  # GeoTIFF
        (42112, 2, "<GDALMetadata/>", (False, True)), (37724, 7, b"Adobe Photoshop", (False, True)), (285, 2, "page", (False, True)),
        (50735, 2, SERIAL.decode(), (False, True)), (330, 4, 8, (False, True)), (305, 2, "software", (False, True)),
    ):
        tags = TiffImagePlugin.ImageFileDirectory_v2()
        tags.tagtype[tag] = kind
        tags[tag] = value
        assert told(saved(photo(), "TIFF", tiffinfo=tags)) == expected, tag
    clear, second = {format: saved(photo(mode="RGBA"), format) for format in ("HEIF", "AVIF")}, photo()
    second.info["exif"] = exif_with(location=True).tobytes()
    with_place = saved(photo(mode="RGBA"), "AVIF", exif=exif_with(location=True).tobytes())
    with_xmp = saved(photo(), "AVIF", xmp=b"<x/>")
    placed = saved(photo(), "MPO", save_all=True, append_images=[photo()], exif=exif_with(location=True).tobytes())  # in both
    broken = saved(photo(), "HEIF", exif=exif_with(date=True).tobytes())
    of_picture, of_alpha = b"cdsc\0\3\0\1\0\1", b"cdsc\0\3\0\1\0\2"
    start = clear["HEIF"].index(b"mdat")
    long = moved(clear["HEIF"], 8)[:start - 4] + b"\0\0\0\1mdat" + struct.pack(">Q", len(clear["HEIF"]) - start + 12) + clear["HEIF"][start + 4:]
    assert of_picture in with_place and b"MM\0*" in broken and b"auxid:1" in clear["HEIF"] and b"rdf+xml" in with_xmp
    for name, data, expected in (
        *((f"{format} with alpha", data, (False, False)) for format, data in clear.items()),
        *((f"{format} and more", data + b"AFTER-6620", (False, True)) for format, data in clear.items()),
        *((f"{format} and a box", data + b"\0\0\0\x0cuuid1234", (False, True)) for format, data in clear.items()),
        ("a length of 64 bits", long, (False, False)),  # as Apple writes them
        ("depth", clear["HEIF"].replace(b"auxid:1", b"auxid:2"), (False, True)),
        ("thumbnail", saved(photo(), "HEIF", thumbnails=[32]), (False, True)),
        ("second picture", saved(photo(), "HEIF", save_all=True, append_images=[photo()]), (False, True)),
        ("its own place", saved(photo(), "HEIF", save_all=True, append_images=[second], primary_index=0), (True, True)),
        ("a place that is not the picture's", with_place.replace(of_picture, of_alpha), (True, True)),
        ("another block", with_xmp.replace(b"rdf+xml", b"c2pa+js"), (False, True)),
        *((f"{format} and {name}", inside_meta(data, box), expected) for format, data in clear.items() for name, box, expected in (
            ("room", b"\0\0\0\x10free" + bytes(8), (False, False)), ("a full free box", b"\0\0\0\x10freeRIDER123", (False, True)),
            ("a full idat", b"\0\0\0\x10idatRIDER123", (False, True)))),
        ("two idat", inside_meta(clear["HEIF"], (b"\0\0\0\x10idat" + bytes(8)) * 2), (False, True)),  # an AVIF with two is damaged
        *((f"{format} and mdat", data + b"\0\0\0\x10mdatRIDER123", (False, True)) for format, data in clear.items()),
        ("AVIF and meta", clear["AVIF"] + clear["AVIF"][32:422], (False, True)),
        ("a place in the second picture only", placed.replace(b"\x88\x25\0\4", b"\x88\x24\0\4", 1), (True, True)),
        ("a second picture", saved(photo(), "MPO", save_all=True, append_images=[photo()]), (False, True)),
        ("broken EXIF", broken.replace(b"MM\0*", b"XX\0*"), (False, True)),
    ):
        assert told(data) == expected, name


def test_a_location_is_found_in_exif_or_xmp():  # a GPS block without a place counted, or a place in XMP missed
    written, version = exif_with(), Image.Exif()
    written[0x8825] = {0: b"\x02\x03\0\0", 29: "2031:07:19"}
    version.load(written.tobytes())  # as it comes out of a file
    loaded = Image.Exif()
    loaded.load(full_exif())
    assert hidden.holds_location(loaded, None)
    assert hidden.holds_location(NO_EXIF, XMP)
    assert hidden.holds_location(NO_EXIF, XMP.decode().encode("utf-16"))
    assert not hidden.holds_location(exif_with(6, date=True), b"<x:xmpmeta/>")
    assert not hidden.holds_location(version, None)


def test_kept_exif_holds_the_date_and_place_but_no_turn_maker_note_or_preview():  # AC9: the preview shows the uncropped photo
    exif = Image.Exif()
    exif.load(full_exif())
    exif[0x0111], exif[0x02BC], exif[0x8649] = 8, b"XMP-5512", b"PREVIEW-3307"  # a TIFF's own tags
    block = hidden.kept_exif(exif, (30, 20))
    assert block and [v for v in (MAKER, b"PREVIEW-3307", b"XMP-5512") if v in block] == []
    kept = Image.Exif()
    kept.load(block)
    assert set(kept) == {0x0132, 0x8769, 0x8825}
    details = kept.get_ifd(0x8769)
    assert (details[0x9003], details[0xA431], details[0xA002], details[0xA003]) == (DATE.decode(), SERIAL.decode(), 30, 20)
    assert float(kept.get_ifd(0x8825)[2]) == pytest.approx(48123457 / 1000003)
    assert hidden.kept_exif(exif_with(6), (30, 20)) is None
    exif[0x010F] = {"not": "writable"}
    assert DATE in (hidden.kept_exif(exif, (30, 20)) or b"")  # one bad value doesn't cost the rest


def test_kept_xmp_has_its_turn_reset_and_no_preview(tmp_path):  # the picture is turned twice, or its preview survives
    assert hidden.kept_xmp(XMP) == XMP.replace(b'Orientation="6"', b'Orientation="1"')
    assert hidden.kept_xmp(b"<tiff:Orientation>8</tiff:Orientation>") == b"<tiff:Orientation>1</tiff:Orientation>"
    assert hidden.kept_xmp(b"<a tiff:Orientation = '3'/>") == b"<a tiff:Orientation = '1'/>"
    assert hidden.kept_xmp(XMP + b"\0\0") == hidden.kept_xmp(XMP)
    for gone in (None, b"", b"<xmp:Thumbnails>abc</xmp:Thumbnails>", XMP.decode().encode("utf-16"), b'<a GImg:image="abc"/>',
                 b'<a GImage:Data="abc"/>', b"<GDepth:Data>abc</GDepth:Data>"):
        assert hidden.kept_xmp(gone) is None
    asked = {"action": "convert", "to": "PNG", "quality": "high", "quality_given": False, "under": None, "size": None,
             "shape": None, "box": None, "turn": None, "keep": True}
    for xmp, keep, notes in ((XMP, True, []), (XMP.decode().encode("utf-16"), True, ["xmp"]), (XMP + b"\0", True, []),
                             (XMP.decode().encode("utf-16"), False, [])):
        (tmp_path / "a.webp").write_bytes(saved(photo(), "WEBP", xmp=xmp))
        with open(tmp_path / "a.webp", "rb") as file:
            assert picture.change(file, asked | {"keep": keep})[3] == notes  # nothing is left out without a word
