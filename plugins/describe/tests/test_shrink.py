"""One untrusted image becomes a small clean JPEG in a child process, or a fixed reason why it doesn't.
Limits and misbehaving children run through work/child.py; what the picture looks like is mostly checked in-process."""

import io
import json
import os
import signal
import struct
import sys
import time
import zlib
from pathlib import Path

import pillow_heif
import pytest
from PIL import Image, ImageCms, PngImagePlugin
from plugkit.cancel import Call, Cancelled

from image.errors import Refused
from work import child, shrink

pillow_heif.register_heif_opener()

FORMATS = {"HEIC": "HEIF", "JPEG": "JPEG", "PNG": "PNG", "WEBP": "WEBP", "TIFF": "TIFF", "AVIF": "AVIF"}
RED, GREEN, BLUE, GRAY = (220, 30, 30), (30, 200, 30), (30, 30, 220), (128, 128, 128)
WHITE = (255, 255, 255)
SRGB = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
RED_IS_BLUE = SRGB.replace(b"rXYZ", b"----").replace(b"bXYZ", b"rXYZ").replace(b"----", b"bXYZ")
STORED_AS = {  # rotation mark -> how the upright picture is turned to be stored under it
    1: None, 2: Image.Transpose.FLIP_LEFT_RIGHT, 3: Image.Transpose.ROTATE_180, 4: Image.Transpose.FLIP_TOP_BOTTOM,
    5: Image.Transpose.TRANSPOSE, 6: Image.Transpose.ROTATE_90, 7: Image.Transpose.TRANSVERSE,
    8: Image.Transpose.ROTATE_270,
}
SECRET = "PLANTED-SECRET"
WORK = str(Path(child.__file__).parent)
BLOCK = "import os\nr, w = os.pipe()\nos.read(r, 1)\n"  # waits for a byte that never comes
JPEG = "b'\\xff\\xd8\\xff'"


def saved(img, format, **options):
    out = io.BytesIO()
    img.save(out, format, **options)
    return out.getvalue()


def quarters():
    """64x32, red and green on top, blue and gray below."""
    img = Image.new("RGB", (64, 32))
    for at, colour in (((0, 0), RED), ((32, 0), GREEN), ((0, 16), BLUE), ((32, 16), GRAY)):
        img.paste(colour, (*at, at[0] + 32, at[1] + 16))
    return img


def png(width, height, depth, colour, rows=b"", *chunks):
    parts = [(b"IHDR", struct.pack(">IIBBBBB", width, height, depth, colour, 0, 0, 0)), *chunks,
             (b"IDAT", zlib.compress(rows)), (b"IEND", b"")]
    return b"\x89PNG\r\n\x1a\n" + b"".join(
        struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data)) for kind, data in parts)


def tiff(bits, photometric, pixels):
    """One row of gray pixels, with the tags Pillow won't write."""
    tags = ((256, 4, len(pixels) * 8 // bits), (257, 4, 1), (258, 3, bits), (259, 3, 1), (262, 3, photometric),
            (273, 4, 8 + 2 + 8 * 12 + 4), (277, 3, 1), (279, 4, len(pixels)))
    data = b"II*\0" + struct.pack("<IH", 8, len(tags))
    return data + b"".join(struct.pack("<HHII", tag, kind, 1, value) for tag, kind, value in tags) + bytes(4) + pixels


def linear_gray():
    """A colour profile for gray whose values are the light itself: 90 looks like 160 in sRGB."""
    white = b"XYZ " + struct.pack(">4x3i", 63190, 65536, 54061)
    curve = b"curv" + struct.pack(">4xIH2x", 1, 256)
    head = struct.pack(">I4xI", 128 + 4 + 24 + len(white + curve), 0x02100000) + b"mntrGRAYXYZ " + bytes(12) + b"acsp" + bytes(28)
    head = (head + white[8:]).ljust(128, b"\0")
    return head + struct.pack(">I4sII4sII", 2, b"wtpt", 156, 20, b"kTRC", 176, 16) + white + curve


def exif_with(**tags):
    exif = Image.Exif()
    exif[0x010F] = SECRET  # the camera's maker
    exif.get_ifd(0x8769)[0x9003] = "2031:02:03 04:05:06"
    exif.get_ifd(0x8825).update({1: "N", 2: (12.0, 34.0, 56.0), 29: SECRET})  # the location
    for tag, value in tags.items():
        exif[int(tag[1:])] = value
    return exif.tobytes()


def look(data):
    """The picture of `data` as the child would send it, made in this process."""
    img = Image.open(io.BytesIO(shrink.jpeg(io.BytesIO(data))))
    assert (img.format, img.mode) == ("JPEG", "RGB")
    return img


def near(pixel, colour, within=25):
    assert all(abs(a - b) <= within for a, b in zip(pixel, colour)), f"{pixel} is not {colour}"


def is_quarters(img):
    assert img.size == (64, 32)
    for at, colour in (((8, 6), RED), ((56, 6), GREEN), ((8, 26), BLUE), ((56, 26), GRAY)):
        near(img.getpixel(at), colour)


@pytest.fixture
def through_child(tmp_path):
    """The child's JPEG for the bytes of an image. The descriptor is at its end, as after hashing the file."""
    def go(data, call=None, **options):
        path = tmp_path / "a.img"
        path.write_bytes(data)
        fd, size = child.open_image(str(path))
        try:
            assert size == len(data)
            os.lseek(fd, 0, os.SEEK_END)
            return child.shrink(fd, size, call or Call(), **options)
        finally:
            os.close(fd)

    return go


@pytest.fixture
def reason(through_child):
    def why(data=b"any", **options):
        with pytest.raises(child.NotDone) as caught:
            through_child(data, **options)
        return str(caught.value)

    return why


@pytest.fixture
def stand_in(tmp_path, monkeypatch):
    """Replaces the child's script by `code`."""
    def use(code):
        script = tmp_path / "stand_in.py"
        script.write_text(code)
        monkeypatch.setattr(child, "SHRINK", str(script))

    return use


# Catches a format that isn't opened, colours mixed up, and a small image that is enlarged.
@pytest.mark.parametrize("name", FORMATS)
def test_each_format_becomes_a_jpeg_of_the_same_picture(name, through_child):
    is_quarters(Image.open(io.BytesIO(through_child(saved(quarters(), FORMATS[name])))))


# Catches a picture turned twice (HEIC, TIFF), the wrong way, or not at all.
@pytest.mark.parametrize("mark", STORED_AS)
def test_every_rotation_mark_gives_an_upright_picture_in_every_format(mark):
    turn = STORED_AS[mark]
    img = quarters() if turn is None else quarters().transpose(turn)
    for pillow in FORMATS.values():
        is_quarters(look(saved(img, pillow, exif=exif_with(_274=mark))))


def test_a_rotation_mark_that_does_not_count_or_cannot_be_read_stops_nothing():
    # Pillow also looks for a mark in the XMP, which means nothing in these two formats.
    is_quarters(look(saved(quarters(), "AVIF", xmp=b'<a tiff:Orientation="6"/>')))
    on_its_side = quarters().transpose(Image.Transpose.ROTATE_90)
    is_quarters(look(saved(on_its_side, "HEIF", xmp=b"<tiff:Orientation>6 </tiff:Orientation>")))
    is_quarters(look(saved(quarters(), "JPEG", exif=b"Exif\0\0nonsense that is no TIFF header")))


# Catches a side that rounds down to 0, and a picture squeezed out of shape.
@pytest.mark.parametrize(("size", "expected"), [
    ((3000, 1500), (1024, 512)), ((1500, 3000), (512, 1024)), ((1, 3000), (1, 1024)), ((1, 5), (1, 5))])
def test_the_longest_side_is_at_most_1024_pixels(size, expected):
    img = look(saved(Image.new("RGB", size, RED), "PNG"))
    assert img.size == expected
    near(img.getpixel((0, 0)), RED)


# Catches see-through parts that turn black, or show the colour hidden under them.
def test_transparency_of_every_kind_becomes_white():
    palette = quarters().quantize(4)
    for name, data in {
        "alpha": saved(Image.new("RGBA", (8, 8), (*RED, 0)), "WEBP"),
        "palette": saved(palette, "PNG", transparency=palette.getpixel((0, 0))),
        "gray and alpha": saved(Image.new("LA", (8, 8), (90, 0)), "PNG"),
        "16-bit gray": png(1, 1, 16, 0, b"\0" + struct.pack(">H", 40000), (b"tRNS", struct.pack(">H", 40000))),
        "16-bit colour": png(1, 1, 16, 2, b"\0" + b"\x12\x34" * 3, (b"tRNS", b"\x12\x34" * 3)),
        "2-bit gray": png(1, 1, 2, 0, b"\0\x80", (b"tRNS", b"\0\x02")),
    }.items():
        assert min(look(data).getpixel((0, 0))) > 245, name
    half = look(saved(Image.new("RGBA", (2000, 2000), (0, 0, 0, 128)), "PNG"))
    near(half.getpixel((500, 500)), (127, 127, 127), 3)


# Catches inverted CMYK, and a profile that can't be used and stops the picture.
def test_cmyk_becomes_rgb():
    for options in ({}, {"icc_profile": SRGB[:16] + b"CMYK" + SRGB[20:]}, {"icc_profile": b"no profile"}):
        near(look(saved(Image.new("CMYK", (16, 16), (0, 255, 255, 0)), "JPEG", **options)).getpixel((8, 8)), (255, 0, 0), 60)


# Catches colours that are sent as the file's profile numbers them, not as they look.
def test_a_colour_profile_is_applied():
    near(look(saved(Image.new("RGB", (8, 8), (255, 0, 0)), "PNG", icc_profile=RED_IS_BLUE)).getpixel((4, 4)), (0, 0, 255), 8)
    gray = linear_gray()
    for img in (Image.new("L", (8, 8), 90), Image.new("LA", (8, 8), (90, 255))):
        near(look(saved(img, "PNG", icc_profile=gray)).getpixel((4, 4)), (160, 160, 160), 3)
    near(look(saved(Image.new("L", (8, 8), 90), "JPEG", icc_profile=SRGB)).getpixel((4, 4)), (90, 90, 90), 3)  # doesn't fit


# Catches 16-bit gray clipped to white.
def test_more_than_8_bits_per_channel_become_8():
    for name, data, pixel in (
        ("gray", png(1, 1, 16, 0, b"\0" + struct.pack(">H", 40000)), (156, 156, 156)),
        ("colour", png(1, 1, 16, 2, b"\0" + struct.pack(">HHH", 65535, 32768, 0)), (255, 128, 0)),
        ("gray TIFF", saved(Image.new("I;16", (2, 2), 40000), "TIFF"), (156, 156, 156)),
        ("12 bits", tiff(12, 1, b"\xc0\x0c\x00"), (191, 191, 191)),
        ("white is 0", tiff(16, 0, struct.pack("<H", 60000)), (22, 22, 22)),
    ):
        got = look(data).getpixel((0, 0))
        assert all(abs(a - b) <= 4 for a, b in zip(got, pixel)), (name, got)


# Catches the location, the camera or a comment sent along with the picture: Pillow copies a comment by itself.
def test_nothing_the_file_says_is_in_the_jpeg():
    xmp = f"<x:xmpmeta xmlns:x='adobe:ns:meta/'>{SECRET}</x:xmpmeta>"
    text = PngImagePlugin.PngInfo()
    text.add_text("Comment", SECRET)
    text.add_itxt("XML:com.adobe.xmp", xmp)
    more = {"JPEG": {"comment": SECRET.encode(), "xmp": xmp.encode()}, "PNG": {"pnginfo": text}, "TIFF": {}}
    for name, pillow in FORMATS.items():
        exif = exif_with(_700=xmp.encode()) if name == "TIFF" else exif_with()
        data = saved(quarters(), pillow, exif=exif, icc_profile=SRGB, dpi=(301, 301), **more.get(name, {"xmp": xmp.encode()}))
        assert SECRET.encode() in data, name
        out = shrink.jpeg(io.BytesIO(data))
        assert SECRET.encode() not in out, name
        at, segments = 2, []
        while out[at + 1] != 0xDA:  # up to the pixels
            segments.append(out[at + 1])
            at += 2 + int.from_bytes(out[at + 2:at + 4])
        assert [kind for kind in segments if kind >= 0xE0] == [0xE0], name  # only the header every JPEG file has
        assert Image.open(io.BytesIO(out)).info.get("dpi") is None, name


def refused(data):
    with pytest.raises(Refused) as caught:
        shrink.jpeg(io.BytesIO(data))
    return caught.value.code


# Catches an animation described by its first frame, and a phone's photo with a second picture in it refused.
def test_animations_and_pages_are_refused_but_a_still_with_extra_pictures_is_not():
    first, more = quarters(), {"save_all": True, "append_images": [Image.new("RGB", (64, 32), BLUE)]}
    for pillow in ("PNG", "WEBP", "TIFF", "AVIF"):
        assert refused(saved(first, pillow, **more)) == "frames", pillow
    is_quarters(look(saved(first, "MPO", **more)))
    heic = saved(first, "HEIF", **more)
    is_quarters(look(heic))
    for film in (heic[:8] + b"hevc" + heic[12:], heic + struct.pack(">I", 12) + b"moov" + bytes(4)):
        assert refused(film) == "frames"


# Catches a cut-off photo read as half a picture, and a camera RAW file described by its preview.
def test_damaged_and_unsupported_files_are_told_apart():
    for pillow in FORMATS.values():
        data = saved(Image.effect_noise((64, 64), 90).convert("RGB"), pillow)
        assert (refused(data[:len(data) // 2]), refused(data[:20])) == ("damaged", "damaged"), pillow
    raw = Image.Exif()
    raw[254] = 1
    for data in (b"", b"just some text", saved(quarters(), "GIF"), saved(quarters(), "TIFF", tiffinfo=raw)):
        assert refused(data) == "format"


def test_a_bad_image_has_its_reason_and_the_next_one_is_read(through_child, reason):  # AC20
    bomb = png(50_000, 50_000, 8, 2, bytes(9_000_000))
    started = time.monotonic()
    assert reason(bomb) == reason(png(10_001, 10_000, 8, 2)) == "too large: over 100 megapixels"
    assert reason(saved(quarters(), "PNG")[:-40]) == "damaged"
    assert reason(b"some words") == "not a supported image"
    film = saved(quarters(), "WEBP", save_all=True, append_images=[Image.new("RGB", (64, 32))])
    assert reason(film) == "animated or multi-page, which is not supported"
    is_quarters(Image.open(io.BytesIO(through_child(saved(quarters(), "PNG")))))
    assert time.monotonic() - started < 20


def test_only_a_regular_file_of_at_most_100_mb_is_opened(tmp_path):  # AC20
    image, link, fifo, large = (tmp_path / name for name in ("a.png", "link.png", "fifo.png", "large.png"))
    image.write_bytes(b"12345")
    link.symlink_to(image)  # as if swapped in after the listing
    os.mkfifo(fifo)
    with open(large, "wb") as fh:
        fh.truncate(100_000_001)
    for path, why in ((link, "cannot be read"), (fifo, "cannot be read"), (tmp_path / "gone", "cannot be read"),
                      (tmp_path, "cannot be read"), (large, "over 100 MB")):
        with pytest.raises(child.NotDone) as caught:
            child.open_image(str(path))
        assert str(caught.value) == why, path.name


def test_an_endless_decode_is_stopped(stand_in, reason):  # AC20
    stand_in(BLOCK)
    assert reason(timeout=0.5) == "takes too long"


def test_a_cancel_ends_the_child_and_is_not_the_images_fault(stand_in, through_child):  # AC22
    stand_in(BLOCK)
    call = Call()
    started = time.monotonic()
    with pytest.raises(Cancelled):
        through_child(b"any", call, timeout=20, tick=call.stop)
    assert time.monotonic() - started < 2
    assert call.procs[0].wait(timeout=5) == -signal.SIGKILL


GOES_WRONG = [  # what the stand-in does, the reason shown
    ("import os, signal\nos.kill(os.getpid(), signal.SIGSEGV)", "damaged"),
    ("import os, signal\nos.kill(os.getpid(), signal.SIGKILL)", "needs too much memory"),  # the OOM killer
    (f"print({json.dumps({'error': 'memory'})!r})", "needs too much memory"),
    (f"print({json.dumps({'error': SECRET})!r})", "damaged"),
    (f"print({json.dumps({'error': ['memory']})!r})", "damaged"),
    (f"print('not JSON {SECRET}')", "damaged"),
    ("print('[' * 5_000)", "damaged"),
    ("print('[]')", "damaged"),
    ("pass", "damaged"),
    ("import os\nos.write(1, b'\\x89PNG\\r\\n\\x1a\\n')", "damaged"),
    (f"import sys\nsys.stdout.buffer.write({JPEG} + bytes(1_999_998))", "damaged"),  # one byte too many
    (f"import os\nos.write(1, {JPEG})\nwhile True:\n    os.write(1, b'x' * 65536)", "damaged"),  # endless output
    (f"import os\nos.write(1, {JPEG})\nraise SystemExit(3)", "damaged"),
    (f"import sys\nsys.stderr.write('{SECRET}')\nraise ValueError('{SECRET}')", "damaged"),
]


def test_a_child_that_goes_wrong_is_a_fixed_reason_that_quotes_nothing(stand_in, through_child, reason, capfd):
    stand_in(f"import sys\nsys.stdout.buffer.write({JPEG} + bytes(1_999_997))")
    assert len(through_child(b"any")) == 2_000_000  # what the cases below spoil
    for code, expected in GOES_WRONG:
        stand_in(code)
        assert reason(timeout=20) == expected, code
    assert capfd.readouterr() == ("", "")


def test_the_child_gets_neither_the_name_nor_the_environment(stand_in, through_child, monkeypatch):
    monkeypatch.setenv("DOCK_TEST_SECRET", SECRET)
    stand_in("import os, sys\nif 'DOCK_TEST_SECRET' in os.environ or 'a.img' in str(sys.argv):\n    sys.exit(1)\n"
             f"os.write(1, {JPEG})")
    assert through_child(b"any") == b"\xff\xd8\xff"


@pytest.mark.skipif(sys.platform != "linux", reason="macOS refuses RLIMIT_AS")
def test_the_child_runs_out_of_memory_at_its_limit(stand_in, reason):  # AC20
    stand_in(f"import sys\nsys.path.insert(0, {WORK!r})\nimport shrink\n"
             "shrink.load.read = lambda file, most: bytearray(2 << 30)\nshrink.main()")
    assert reason() == "needs too much memory"
