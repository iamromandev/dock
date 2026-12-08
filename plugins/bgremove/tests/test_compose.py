"""Putting a mask into an image as its alpha channel."""

import pytest
from PIL import Image

from image import compose


def gradient(w, h):
    return Image.frombytes("L", (w, h), bytes(x * 255 // (w - 1) for x in range(w)) * h)


def test_the_mask_becomes_the_alpha_and_the_colours_stay():
    img = Image.new("RGB", (64, 40), (10, 120, 200))
    out = compose.cutout(img, gradient(64, 40))
    assert out.mode == "RGBA"
    assert out.getchannel("A").tobytes() == gradient(64, 40).tobytes()
    assert out.convert("RGB").tobytes() == img.tobytes()


def test_a_smaller_mask_is_scaled_up_to_the_image():
    out = compose.cutout(Image.new("RGB", (128, 80)), gradient(64, 40))
    assert out.size == (128, 80)
    alpha = out.getchannel("A")
    assert alpha.getpixel((0, 40)) <= 2 and alpha.getpixel((127, 40)) >= 253


def test_the_mask_is_scaled_up_with_bicubic():
    mask = gradient(64, 40)
    out = compose.cutout(Image.new("RGB", (128, 80)), mask)
    assert out.getchannel("A").tobytes() == mask.resize((128, 80), Image.Resampling.BICUBIC).tobytes()


def striped(w, h):
    """Columns of 4 px alternating dark and light, so a shift or a scale shows."""
    img = Image.new("RGB", (w, h))
    for x in range(w):
        img.paste((20, 20, 20) if x // 4 % 2 else (230, 230, 230), (x, 0, x + 1, h))
    return img


def halves(w, h):
    """A mask that is 0 on the left half and 255 on the right half."""
    mask = Image.new("L", (w, h), 0)
    mask.paste(255, (w // 2, 0, w, h))
    return mask


def test_over_color_fills_the_background_and_keeps_the_subject():
    img = striped(80, 80)
    out = compose.over_color(img, halves(80, 80), (255, 0, 0))
    assert out.mode == "RGB"
    assert out.getpixel((10, 40)) == (255, 0, 0)
    assert out.crop((40, 0, 80, 80)).tobytes() == img.crop((40, 0, 80, 80)).tobytes()


def test_cover_scales_the_background_to_cover_and_centre_crops():
    bg = Image.new("RGB", (200, 50))  # 4:1 into a square: scaled up by 2 to 400x100, then cropped to the middle 100 px
    bg.paste((0, 0, 255), (0, 0, 100, 50))
    bg.paste((0, 255, 0), (100, 0, 200, 50))
    out = compose.over_image(striped(100, 100), Image.new("L", (100, 100), 0), compose.cover(bg, (100, 100)))
    assert out.size == (100, 100)
    assert out.getpixel((10, 50)) == (0, 0, 255) and out.getpixel((90, 50)) == (0, 255, 0)  # both halves of the crop


def test_over_image_shows_the_backdrop_where_the_mask_is_zero():
    out = compose.over_image(Image.new("RGB", (64, 64)), halves(64, 64), Image.new("RGB", (64, 64), (9, 9, 9)))
    assert out.getpixel((5, 5)) == (9, 9, 9) and out.getpixel((60, 5)) == (0, 0, 0)


@pytest.mark.parametrize("bg_size,frame", [((64, 5000), (400, 300)), ((100, 100), (100, 100)), ((50, 50), (200, 100)), ((300, 500), (64, 64))])
def test_cover_resizes_once_straight_to_the_frame_size(monkeypatch, bg_size, frame):
    sizes = []
    real = Image.Image.resize

    def resize(self, size, *args, **kw):
        sizes.append(tuple(size))
        return real(self, size, *args, **kw)

    monkeypatch.setattr(Image.Image, "resize", resize)
    out = compose.cover(Image.new("RGB", bg_size, (9, 9, 9)), frame)
    assert out.size == frame and sizes == [frame]  # no intermediate larger than the frame
    assert out.getextrema() == ((9, 9), (9, 9), (9, 9))


def test_cover_of_a_frame_sized_background_is_unchanged():
    bg = striped(100, 100)
    assert compose.cover(bg, (100, 100)).tobytes() == bg.tobytes()


def test_cover_upscales_and_keeps_the_centre_edge_in_place():
    bg = Image.new("RGB", (50, 50), (255, 0, 0))  # red above, blue below: the edge is at the middle row
    bg.paste((0, 0, 255), (0, 25, 50, 50))
    out = compose.cover(bg, (200, 100))  # scale 4 to 200x200, the middle 100 rows: the edge stays at row 50
    assert out.size == (200, 100)
    assert out.getpixel((100, 44))[0] > 240 and out.getpixel((100, 55))[2] > 240
    assert out.getpixel((100, 49))[0] > 150 and out.getpixel((100, 50))[2] > 150


def test_over_blur_keeps_the_subject_and_blurs_the_rest():
    img = striped(120, 80)
    out = compose.over_blur(img, halves(120, 80), 6)
    assert out.crop((60, 0, 120, 80)).tobytes() == img.crop((60, 0, 120, 80)).tobytes()
    assert out.crop((0, 0, 50, 80)).tobytes() != img.crop((0, 0, 50, 80)).tobytes()
    assert out.getpixel((20, 40))[0] not in (20, 230)  # a stripe edge got mixed


def test_over_blur_of_a_big_image_is_blurred_at_a_reduced_scale_and_has_the_same_size():
    img = striped(2600, 1800)  # 4.7 MP
    out = compose.over_blur(img, Image.new("L", img.size, 0), 20)
    assert out.size == img.size and out.getpixel((1300, 900))[0] not in (20, 230)


@pytest.mark.parametrize("size,resized", [((2000, 2000), False), ((2001, 2000), True)])
def test_blurred_reduces_only_above_4_megapixels(monkeypatch, size, resized):
    sizes = []
    real = Image.Image.resize
    monkeypatch.setattr(Image.Image, "resize", lambda self, s, *a, **k: (sizes.append(tuple(s)), real(self, s, *a, **k))[1])
    out = compose.blurred(Image.new("RGB", size), 5)
    assert out.size == size and bool(sizes) is resized


def test_blurred_still_blurs_when_the_scaled_radius_is_under_1():
    img = striped(2600, 1800)  # 4.7 MP: the radius 1 becomes about 0.9
    out = compose.blurred(img, 1)
    assert out.size == img.size and out.crop((0, 0, 40, 40)).tobytes() != img.crop((0, 0, 40, 40)).tobytes()
