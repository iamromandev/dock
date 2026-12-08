"""Opening an image safely: limits, orientation, colour profile, mode."""


import pytest
from PIL import Image, ImageCms

from image import load
from plugkit.cancel import Failure

PROFILE = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()


def save(path, img, fmt=None, **kw):
    img.save(path, fmt, **kw)
    return str(path)


def test_exif_orientation_is_applied(tmp_path):
    exif = Image.Exif()
    exif[0x0112] = 6  # rotate 90 clockwise to view: a 100x60 file shows as 60x100
    path = save(tmp_path / "a.jpg", Image.new("RGB", (100, 64), "red"), exif=exif)
    assert load.open_image(path).img.size == (64, 100)


def test_the_icc_profile_is_kept(tmp_path):
    path = save(tmp_path / "a.png", Image.new("RGB", (80, 80), "red"), icc_profile=PROFILE)
    assert load.open_image(path).icc == PROFILE


def test_a_60_megapixel_image_is_refused_before_decoding(tmp_path):
    path = save(tmp_path / "big.png", Image.new("1", (10000, 6000)))
    with pytest.raises(Failure, match="megapixel"):
        load.open_image(path)


def test_a_decompression_bomb_is_refused_with_a_clear_error(tmp_path):
    path = save(tmp_path / "bomb.png", Image.new("1", (20000, 10000)))
    with pytest.raises(Failure, match="too large"):
        load.open_image(path)


def test_a_file_over_the_size_limit_is_refused(tmp_path, monkeypatch):
    path = save(tmp_path / "a.png", Image.new("RGB", (80, 80)))
    monkeypatch.setattr(load, "MAX_FILE_BYTES", 10)
    with pytest.raises(Failure, match="MB"):
        load.open_image(path)


@pytest.mark.parametrize("size", [(63, 200), (200, 63)])
def test_an_image_under_64_px_on_a_side_is_refused(tmp_path, size):
    with pytest.raises(Failure, match="64"):
        load.open_image(save(tmp_path / "t.png", Image.new("RGB", size)))


def test_an_animated_webp_uses_its_first_frame_and_warns(tmp_path):
    frames = [Image.new("RGB", (80, 80), c) for c in ("red", "blue")]
    path = tmp_path / "a.webp"
    frames[0].save(path, save_all=True, append_images=frames[1:], duration=100, lossless=True)
    got = load.open_image(str(path))
    assert got.img.getpixel((5, 5)) == (255, 0, 0)
    assert any("animated" in w for w in got.warnings)


def test_cmyk_becomes_rgb_and_its_profile_is_not_carried_over(tmp_path):
    path = save(tmp_path / "c.jpg", Image.new("CMYK", (80, 80), (0, 255, 255, 0)), icc_profile=PROFILE)
    got = load.open_image(path)
    assert got.img.mode == "RGB" and got.icc is None
    assert got.warnings


def palette_with_transparency():
    img = Image.new("P", (80, 80), 0)
    img.putpalette([10, 20, 30] + [0] * 765)
    img.info["transparency"] = 0
    return img, {"transparency": 0}


@pytest.mark.parametrize("make", [
    lambda: (Image.new("RGBA", (80, 80), (10, 20, 30, 0)), {}),
    lambda: (Image.new("LA", (80, 80), (10, 0)), {}),
    palette_with_transparency,
])
def test_transparent_pixels_become_white_not_black(tmp_path, make):
    img, kw = make()
    got = load.open_image(save(tmp_path / "a.png", img, **kw))
    assert (got.img.mode, got.img.getpixel((1, 1))) == ("RGB", (255, 255, 255))


def test_half_transparent_pixels_blend_with_white(tmp_path):
    got = load.open_image(save(tmp_path / "a.png", Image.new("RGBA", (80, 80), (0, 0, 0, 128)))).img
    assert 120 <= got.getpixel((1, 1))[0] <= 135


def test_a_file_that_is_not_an_image_is_refused(tmp_path):
    p = tmp_path / "a.png"
    p.write_bytes(b"nope")
    with pytest.raises(Failure, match="not a readable"):
        load.open_image(str(p))


def test_a_16_bit_gray_png_keeps_its_brightness_proportionally(tmp_path):
    img = Image.new("I;16", (80, 64))
    img.putdata([x * 65535 // 79 for _ in range(64) for x in range(80)])
    got = load.open_image(save(tmp_path / "g.png", img)).img
    assert got.mode == "RGB"
    for x in (0, 40, 79):
        assert abs(got.getpixel((x, 5))[0] - x * 65535 // 79 // 256) <= 1
    assert got.getpixel((40, 5))[0] == got.getpixel((40, 5))[2]


def test_an_mpo_with_two_images_uses_the_first_without_an_animation_warning(tmp_path):
    frames = [Image.new("RGB", (80, 80), c) for c in ("red", "blue")]
    path = tmp_path / "a.jpg"
    frames[0].save(path, "MPO", save_all=True, append_images=frames[1:])
    got = load.open_image(str(path))
    assert got.img.getpixel((5, 5))[0] > 200 and got.warnings == []
