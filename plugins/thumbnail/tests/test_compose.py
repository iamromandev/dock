"""Cropping, fitting and drawing the title: pure image work, no server."""

import io
import unicodedata

import pytest
from PIL import Image

from plugkit.cancel import Failure
from thumb import compose

TITLE = "OPEN THE BIG DOOR"


def solid(size, colour=(128, 128, 128), fmt="PNG"):
    buf = io.BytesIO()
    Image.new("RGB", size, colour).save(buf, fmt)
    return buf.getvalue()


def white_box(img):
    """The bounding box of the near-white pixels (the text fill)."""
    mask = img.convert("L").point(lambda v: 255 if v > 245 else 0)
    box = mask.getbbox()
    assert box
    return box


@pytest.mark.parametrize("fmt, final, generated", [
    ("youtube", (1280, 720), (1280, 720)),
    ("square", (1080, 1080), (1088, 1088)),
    ("vertical", (1080, 1920), (1088, 1936)),
])
def test_sizes_and_fit_crops_the_centre_to_the_exact_size(fmt, final, generated):
    # catches: a wrong size table, or a crop that is not centred / a resize that is not to the exact size
    assert compose.SIZES[fmt] == (generated, final)
    src = Image.new("RGB", generated, (0, 0, 0))
    src.paste((255, 0, 0), (generated[0] // 2 - 4, 0, generated[0] // 2 + 4, generated[1]))
    buf = io.BytesIO()
    src.save(buf, "PNG")
    out = compose.fit(buf.getvalue(), generated, final)
    assert out.size == final
    assert out.getpixel((final[0] // 2, final[1] // 2))[0] > 200
    assert out.getpixel((10, 10)) == (0, 0, 0)


def test_fit_refuses_a_png_of_the_wrong_size():
    # catches: a server answering another size being accepted
    with pytest.raises(Failure, match="size"):
        compose.fit(solid((512, 512)), (1280, 720), (1280, 720))


def test_fit_refuses_a_non_png_and_garbage():
    # catches: a JPEG or junk being decoded
    for data in (solid((1280, 720), fmt="JPEG"), b"\x89PNG\r\n\x1a\nnonsense"):
        with pytest.raises(Failure, match="PNG"):
            compose.fit(data, (1280, 720), (1280, 720))


def test_fit_refuses_a_picture_above_8m_pixels_and_restores_the_limit():
    # catches: no plugin limit between 8M pixels and Pillow's own 2x error threshold, or the limit left changed
    before = Image.MAX_IMAGE_PIXELS
    with pytest.raises(Failure, match="too large"):
        compose.fit(solid((3000, 3000), (1, 2, 3)), (3000, 3000), (1280, 720))
    assert before == Image.MAX_IMAGE_PIXELS


def test_fit_refuses_a_16_bit_picture():
    # catches: an I;16 PNG being squashed to a wrong-looking RGB image
    buf = io.BytesIO()
    Image.new("I;16", (1280, 720), 40000).save(buf, "PNG")
    with pytest.raises(Failure, match="unexpected format"):
        compose.fit(buf.getvalue(), (1280, 720), (1280, 720))


@pytest.mark.parametrize("fmt", ["youtube", "vertical"])
def test_wrap_gives_at_most_three_lines_within_ninety_percent(fmt):
    # catches: a fourth line, or a line wider than 90% of the width
    title = "A long title about many things that go on and on and on again"[:60]
    assert len(title) == 60
    _, final = compose.SIZES[fmt]
    font, lines = compose.wrap(title, final)
    assert 1 <= len(lines) <= 3
    assert all(font.getlength(line) <= 0.9 * final[0] for line in lines)


def test_wrap_starts_big_and_breaks_a_word_that_never_fits():
    # catches: no shrinking for a short title, or an overlong word running off the picture
    font, lines = compose.wrap("Hi", (1280, 720))
    assert lines == ["Hi"] and font.size == round(0.11 * 720)
    font, lines = compose.wrap("W" * 80, (1280, 720))
    assert len(lines) <= 3 and all(font.getlength(x) <= 0.9 * 1280 for x in lines)
    assert font.size == round(0.04 * 720)


def test_draw_darkens_the_band_and_leaves_the_rest_alone():
    # catches: no overlay, an overlay over the whole picture, or a wrong opacity
    src = Image.new("RGB", (1280, 720), (200, 200, 200))
    out = compose.draw(src, TITLE, "youtube")
    assert compose.encode(out).startswith(b"\x89PNG")
    left, top, right, bottom = white_box(out)
    assert out.getpixel((10, 10)) == (200, 200, 200)
    band = out.getpixel((left - 20, (top + bottom) // 2))
    assert all(abs(c - 200 * 0.45) <= 2 for c in band)


def test_draw_places_youtube_text_at_the_bottom_and_vertical_at_thirty_percent():
    # catches: the block at the wrong height, or vertical not centred at 30%
    out = compose.draw(Image.new("RGB", (1280, 720), (90, 90, 90)), TITLE, "youtube")
    assert 0.80 * 720 <= white_box(out)[3] <= 0.93 * 720
    out = compose.draw(Image.new("RGB", (1080, 1920), (90, 90, 90)), TITLE, "vertical")
    _, top, _, bottom = white_box(out)
    assert abs((top + bottom) / 2 - 0.30 * 1920) <= 0.03 * 1920


def test_draw_does_not_change_its_source_image():
    # catches: drawing in place so the plain crop is lost
    src = Image.new("RGB", (1280, 720), (10, 20, 30))
    compose.draw(src, TITLE, "youtube")
    assert src.getpixel((640, 650)) == (10, 20, 30)


def test_can_draw_accepts_latin_and_refuses_cjk():
    # catches: a title the font cannot draw reaching the picture as boxes
    assert compose.can_draw("Café déjà vu — Привет")
    assert not compose.can_draw("你好")
    assert not compose.can_draw("你好 hello")


@pytest.mark.parametrize("text", ["שלום", "مرحبا", "नमस्ते", "hello שלום", "ไทย"])
def test_can_draw_refuses_rtl_and_shaping_scripts(text):
    # catches: reversed or unjoined Arabic, Hebrew or Indic text drawn because the font has the glyphs
    assert not compose.can_draw(text)


def test_can_draw_accepts_combining_marks_cyrillic_and_greek():
    # catches: the allow-list being too narrow for scripts that render correctly
    assert compose.can_draw("e\u0301 Привет Ελληνικά")


def test_draw_centres_the_text_in_the_band():
    # catches: the padding above and below the text differing (line box instead of the real ink box)
    out = compose.draw(Image.new("RGB", (1280, 720), (200, 200, 200)), TITLE, "youtube")
    rows = [y for y in range(720) if out.getpixel((10, y)) == (200, 200, 200)]
    gray = out.convert("L")
    band = [y for y in range(720) if gray.getpixel((640 - 600, y)) < 150 or gray.getpixel((640, y)) < 150]
    ink = [y for y in range(720) if any(gray.getpixel((x, y)) > 245 for x in range(0, 1280, 2))]
    assert rows and band and ink
    assert abs((ink[0] - band[0]) - (band[-1] - ink[-1])) <= 2


class Mono:
    """A font stub: every character is 10 wide."""

    @staticmethod
    def getlength(s):
        return 10 * len(s)


def test_truncated_drops_a_cut_off_mark_with_its_base():
    # catches: an ellipsis after a base whose combining mark was cut off or a mark left dangling
    lines = ["x", "y", "ab\u0301cd", "z"]
    out = compose.truncated(lines, Mono, 40, 0)
    assert out == ["x", "y", "a…"]


def test_broken_never_splits_a_base_from_its_marks():
    # catches: a line starting with a bare combining mark
    out = compose.broken(["ab\u0301\u0302cd"], Mono, 30, 0)
    assert "".join(out) == "ab\u0301\u0302cd"
    assert all(not unicodedata.combining(p[0]) for p in out)
    assert "b\u0301\u0302" in out
