"""One untrusted image becomes its measures and a thumbnail in a child process, or a fixed reason why it doesn't."""

import io
import json
import os
import random
import signal
import struct
import sys
import time
import zlib
from pathlib import Path

import pillow_heif
import pytest
from PIL import Image, ImageDraw, ImageFilter, PngImagePlugin
from plugkit.cancel import Call, Cancelled

from files.sources import Source
from image import load, measure
from work import child, look, match, pool

pillow_heif.register_heif_opener()

FORMATS = ("HEIF", "JPEG", "PNG", "WEBP", "TIFF", "AVIF")
STORED_AS = {  # rotation mark -> how the upright picture is turned to be stored under it
    1: None, 2: Image.Transpose.FLIP_LEFT_RIGHT, 3: Image.Transpose.ROTATE_180, 4: Image.Transpose.FLIP_TOP_BOTTOM,
    5: Image.Transpose.TRANSPOSE, 6: Image.Transpose.ROTATE_90, 7: Image.Transpose.TRANSVERSE,
    8: Image.Transpose.ROTATE_270,
}
SECRET = "PLANTED-SECRET"
DATE = "2031:02:03 04:05:06"
WORK = str(Path(child.__file__).parent)
BLOCK = "import os\nr, w = os.pipe()\nos.read(r, 1)\n"  # waits for a byte that never comes


def saved(img, format, **options):
    out = io.BytesIO()
    img.save(out, format, **options)
    return out.getvalue()


def scene(seed=1, size=(800, 600)):
    """A picture with structure: rectangles of many colours."""
    rng = random.Random(seed)
    img = Image.new("RGB", size, (128, 128, 128))
    draw = ImageDraw.Draw(img)
    for _ in range(60):
        x, y = rng.randrange(size[0]), rng.randrange(size[1])
        draw.rectangle((x, y, x + rng.randrange(20, 250), y + rng.randrange(20, 200)),
                       tuple(rng.randrange(256) for _ in range(3)))
    return img


def png(width, height):
    parts = [(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)), (b"IDAT", zlib.compress(b"")), (b"IEND", b"")]
    return b"\x89PNG\r\n\x1a\n" + b"".join(
        struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data)) for kind, data in parts)


def exif_with(date=DATE, mark=None):
    exif = Image.Exif()
    exif[0x010F] = SECRET  # the camera's maker
    exif.get_ifd(0x8769)[0x9003] = date
    exif.get_ifd(0x8825).update({1: "N", 2: (12.0, 34.0, 56.0), 29: SECRET})  # the location
    if mark:
        exif[274] = mark
    return exif.tobytes()


def looked(path, call=None, **options):
    """The Look of the file at `path`. The descriptor is at its end, as after hashing the file."""
    fd, size = child.open_image(str(path))
    try:
        os.lseek(fd, 0, os.SEEK_END)
        return child.look(fd, size, call or Call(), **options)
    finally:
        os.close(fd)


@pytest.fixture
def through_child(tmp_path):
    def go(data, call=None, **options):
        path = tmp_path / "a.img"
        path.write_bytes(data)
        return looked(path, call, **options)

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
        monkeypatch.setattr(child, "LOOK", str(script))

    return use


# Catches the sizes of the small or the stored picture instead of the full upright one, and HEIF turned twice.
def test_width_and_height_are_of_the_full_picture_the_right_way_up():
    upright = Image.new("RGB", (1600, 800), (200, 30, 30))
    upright.paste((30, 30, 220), (0, 0, 400, 200))
    for mark, turn in STORED_AS.items():
        stored = upright if turn is None else upright.transpose(turn)
        for format in FORMATS:
            got = load.read(io.BytesIO(saved(stored, format, exif=exif_with(mark=mark))), 1024)
            assert (got.width, got.height, got.img.size) == (1600, 800, (1024, 512)), (format, mark)
            red, _, blue = got.img.getpixel((40, 40))
            assert blue > 180 > 80 > red, (format, mark)


# Catches the date read from the wrong block, and a broken EXIF that stops the picture.
def test_the_date_taken_is_read_or_none():
    for format in FORMATS:
        assert load.read(io.BytesIO(saved(scene(), format, exif=exif_with())), 1024).taken == DATE, format
    for exif in (b"", b"Exif\0\0nonsense that is no TIFF header"):
        assert load.read(io.BytesIO(saved(scene(), "JPEG", exif=exif)), 1024).taken is None


# Catches comparisons the wrong way round, rows and columns swapped, and values in the wrong order.
def test_the_measures_of_a_picture_that_gets_lighter_to_the_right(through_child):
    ramp = Image.linear_gradient("L").transpose(Image.Transpose.ROTATE_90).resize((272, 272)).convert("RGB")
    got = through_child(saved(ramp, "PNG", exif=exif_with()))
    assert (got.width, got.height, got.taken, got.flat) == (272, 272, DATE, False)
    assert got.bits == b"\xff" * 32 + bytes(32)
    assert len(got.gray) == 256 and list(got.gray[:16]) == sorted(got.gray[:16]) and got.gray[:16] == got.gray[-16:]
    assert len(got.tone) == 48 and got.tone[0] < got.tone[9] and got.tone[0:3] == got.tone[36:39]
    assert all(abs(c - 128) <= 1 for c in got.tone[1::3] + got.tone[2::3])
    assert got.thumbnail.startswith(b"\xff\xd8\xff")


# Catches flatness judged by gray alone (red and green of one brightness), or noise that makes white "not flat".
def test_only_an_image_of_almost_one_colour_is_flat():
    white = Image.new("RGB", (320, 320), (250, 250, 250))
    white.paste((244, 244, 244), (0, 0, 20, 20))
    halves = Image.new("RGB", (320, 320), (255, 0, 0))
    halves.paste((0, 130, 0), (160, 0, 320, 320))
    assert measure.measures(white)["flat"] is True
    assert measure.measures(halves)["flat"] is False


# Catches a sharpness that doesn't fall with a blur, or that a shift of the same shot changes.
def test_a_blurred_picture_is_less_sharp_and_a_shifted_one_is_not():
    img = scene().filter(ImageFilter.GaussianBlur(0.5))
    sharp = measure.measures(img)["sharp"]
    assert measure.measures(img.filter(ImageFilter.GaussianBlur(1.5)))["sharp"] < sharp
    assert abs(measure.measures(img.crop((4, 4, 800, 600)))["sharp"] - sharp) <= 1
    assert measure.measures(Image.new("RGB", (1, 1)))["sharp"] == 0


# Catches a thumbnail over the size that the page allows, and a small picture that is enlarged.
def test_the_thumbnail_is_small_in_pixels_and_bytes():
    noise = Image.merge("RGB", [Image.effect_noise((1024, 1024), 120) for _ in range(3)])
    data = measure.thumbnail(noise)
    assert len(data) <= measure.MAX_THUMBNAIL and max(Image.open(io.BytesIO(data)).size) <= 320
    assert Image.open(io.BytesIO(measure.thumbnail(scene()))).size == (320, 240)
    assert Image.open(io.BytesIO(measure.thumbnail(scene(size=(100, 50))))).size == (100, 50)


# Catches the location, the camera, a comment or a profile copied into the thumbnail.
def test_nothing_the_file_says_is_in_the_thumbnail():
    text = PngImagePlugin.PngInfo()
    text.add_text("Comment", SECRET)
    more = {"JPEG": {"comment": SECRET.encode()}, "PNG": {"pnginfo": text}}
    for format in FORMATS:
        data = saved(scene(), format, exif=exif_with(), **more.get(format, {}))
        assert SECRET.encode() in data, format
        _, _, out = look.answer(io.BytesIO(data)).partition(b"\n")
        assert SECRET.encode() not in out, format
        at, segments = 2, []
        while out[at + 1] != 0xDA:  # up to the pixels
            segments.append(out[at + 1])
            at += 2 + int.from_bytes(out[at + 2:at + 4])
        assert [kind for kind in segments if kind >= 0xE0] == [0xE0], format  # only the header every JPEG has


def test_a_bad_image_has_its_reason_and_the_next_one_is_read(through_child, reason):  # AC21
    started = time.monotonic()
    assert reason(png(50_000, 50_000)) == reason(png(10_001, 10_000)) == "too large: over 100 megapixels"
    assert reason(saved(scene(), "PNG")[:-400]) == "damaged"
    assert reason(b"some words") == "not a supported image"
    film = saved(scene(), "WEBP", save_all=True, append_images=[scene(2)])
    assert reason(film) == "animated or multi-page, which is not supported"
    assert through_child(saved(scene(), "PNG")).width == 800
    assert time.monotonic() - started < 30


def test_only_a_regular_file_of_at_most_100_mb_is_opened(tmp_path):  # AC21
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


def test_an_endless_decode_is_stopped(stand_in, reason):  # AC21
    stand_in(BLOCK)
    assert reason(timeout=0.5) == "takes too long"


def test_a_cancel_ends_the_child_and_is_not_the_images_fault(stand_in, through_child):
    stand_in(BLOCK)

    class Stops(Call):
        def track(self, proc):
            super().track(proc)
            self.stop()

    call = Stops()
    with pytest.raises(Cancelled):
        through_child(b"any", call, timeout=20)
    assert call.procs[0].wait(timeout=5) == -signal.SIGKILL


HEAD = {"width": 8, "height": 6, "taken": DATE, "bits": "ab" * 64, "gray": "01" * 256, "tone": "02" * 48,
        "flat": False, "sharp": 3}
JPEG = b"\xff\xd8\xff"


def says(head, jpeg=JPEG):
    """A child that writes `head` as its line, then `jpeg`."""
    line = head if isinstance(head, bytes) else json.dumps(head).encode()
    return f"import os\nos.write(1, {line + b'\n' + jpeg!r})"


LIES = [{**HEAD, key: value} for key, value in (
    ("width", 0), ("width", -8), ("width", 8.0), ("width", True), ("width", "8"), ("height", 20_000_000),
    ("bits", "ab" * 63), ("bits", "zz" * 64), ("bits", "ab " * 42 + "ab"), ("gray", "01" * 255),
    ("tone", None), ("flat", 0), ("sharp", -1), ("sharp", 1.5), ("sharp", 10**30),
)] + [{k: v for k, v in HEAD.items() if k != "sharp"}, {**HEAD, "name": SECRET}, [], b"[" * 5_000, b"not JSON"]


def test_a_child_that_lies_is_a_damaged_image(stand_in, through_child, reason):
    stand_in(says(HEAD, JPEG + bytes(27_997)))
    got = through_child(b"any")  # what the cases below spoil
    assert (got.width, got.height, got.taken, got.sharp, got.flat) == (8, 6, DATE, 3, False)
    assert (got.bits, got.gray, got.tone) == (b"\xab" * 64, b"\1" * 256, b"\2" * 48)
    assert len(got.thumbnail) == 28_000
    for lie in LIES:
        stand_in(says(lie))
        assert reason() == "damaged", lie
    for jpeg in (b"", b"\x89PNG", JPEG + bytes(27_998)):
        stand_in(says(HEAD, jpeg))
        assert reason() == "damaged", jpeg[:8]


# Catches text from the file that is printed on the page as a date.
def test_a_date_that_is_no_date_becomes_none(stand_in, through_child):
    for taken in (None, 7, SECRET, "2031:13:03 04:05:06", "0000:00:00 00:00:00", "2031:2:3 4:5:6", DATE + "<b>"):
        stand_in(says({**HEAD, "taken": taken}))
        assert through_child(b"any").taken is None, taken


GOES_WRONG = [  # what the stand-in does, the reason shown
    ("import os, signal\nos.kill(os.getpid(), signal.SIGSEGV)", "damaged"),
    ("import os, signal\nos.kill(os.getpid(), signal.SIGKILL)", "needs too much memory"),  # the OOM killer
    (f"print({json.dumps({'error': 'memory'})!r})", "needs too much memory"),
    (f"print({json.dumps({'error': SECRET})!r})", "damaged"),
    (f"print({json.dumps({'error': ['memory']})!r})", "damaged"),
    ("pass", "damaged"),
    ("import os\nwhile True:\n    os.write(1, b'x' * 65536)", "damaged"),  # endless output
    (says(HEAD) + "\nraise SystemExit(3)", "damaged"),
    (f"import sys\nsys.stderr.write('{SECRET}')\nraise ValueError('{SECRET}')", "damaged"),
]


# Catches a good photo called damaged, because its date field makes the child's line too long.
def test_an_endless_date_field_does_not_stop_the_picture(through_child):
    assert through_child(saved(scene(), "JPEG", exif=exif_with("7" * 40_000))).taken is None


def test_a_child_that_goes_wrong_is_a_fixed_reason_that_quotes_nothing(stand_in, reason, capfd):
    for code, expected in GOES_WRONG:
        stand_in(code)
        assert reason(timeout=20) == expected, code
    assert capfd.readouterr() == ("", "")


def test_the_child_gets_neither_the_name_nor_the_environment(stand_in, through_child, monkeypatch):
    monkeypatch.setenv("DOCK_TEST_SECRET", SECRET)
    stand_in("import os, sys\nif 'DOCK_TEST_SECRET' in os.environ or 'a.img' in str(sys.argv):\n    sys.exit(1)\n"
             + says(HEAD))
    assert through_child(b"any").width == 8


def grouped(tmp_path, files):
    """The groups at strict of the files {name: bytes}, each looked at by a child."""
    sources = []
    for name, data in files.items():
        (tmp_path / name).write_bytes(data)
        sources.append(Source(str(tmp_path / name), name, name, "", len(data)))
    photos, skipped = pool.look_at(sources, Call(), lambda done: None)
    assert skipped == []
    return [[one.shown for one in group] for group in match.groups(photos, match.RULES["strict"], lambda: None)]


def test_a_picture_is_found_across_formats_sizes_and_rotation_marks(tmp_path):  # AC4
    img = scene()
    found = grouped(tmp_path, {
        "a.heic": saved(img, "HEIF"),
        "half.jpg": saved(img.resize((400, 300)), "JPEG"),
        "c.png": saved(img, "PNG"),
        "sideways.jpg": saved(img.transpose(STORED_AS[6]), "JPEG", exif=exif_with(mark=6)),
        "another.png": saved(scene(2), "PNG"),
    })
    assert [sorted(group) for group in found] == [["a.heic", "c.png", "half.jpg", "sideways.jpg"]]


def test_an_almost_white_image_is_grouped_with_its_exact_copy_only(tmp_path):  # AC6
    white, other = Image.new("RGB", (300, 200), (250, 250, 250)), Image.new("RGB", (300, 200), (250, 250, 250))
    other.paste((245, 245, 245), (10, 10, 60, 60))
    files = {"a.png": saved(white, "PNG"), "b.png": saved(other, "PNG"), "copy.png": saved(white, "PNG")}
    assert grouped(tmp_path, files) == [["a.png", "copy.png"]]


def test_the_sharp_one_of_two_is_suggested(tmp_path):  # AC7
    img = scene()
    files = {"a.png": saved(img.filter(ImageFilter.GaussianBlur(1.5)), "PNG"), "b.png": saved(img, "PNG")}
    assert grouped(tmp_path, files) == [["b.png", "a.png"]]


@pytest.mark.skipif(sys.platform != "linux", reason="macOS refuses RLIMIT_AS")
def test_the_child_runs_out_of_memory_at_its_limit(stand_in, reason):  # AC21
    stand_in(f"import sys\nsys.path.insert(0, {WORK!r})\nimport look\n"
             "look.load.read = lambda file, most: bytearray(2 << 30)\nlook.main()")
    assert reason() == "needs too much memory"
