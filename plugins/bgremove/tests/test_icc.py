"""Moving pixels and colours between ICC profiles (a missing profile means sRGB)."""

import pytest
from PIL import Image, ImageCms

from conftest import swapped_profile
from image import icc

SRGB = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
OTHER = swapped_profile()


@pytest.mark.parametrize("src,dst,changed", [
    (SRGB, OTHER, True), (None, OTHER, True), (OTHER, None, True), (OTHER, OTHER, False), (None, None, False),
], ids=["srgb-to-other", "none-to-other", "other-to-none", "same", "none-none"])
def test_convert_moves_pixels_only_between_different_profiles(src, dst, changed):
    out = icc.convert(Image.new("RGB", (8, 8), (200, 40, 40)), src, dst)
    assert out.mode == "RGB" and (out.getpixel((1, 1)) != (200, 40, 40)) is changed


def test_color_is_converted_into_the_subjects_profile():
    assert icc.color((255, 0, 0), None) == (255, 0, 0)
    assert icc.color((255, 0, 0), OTHER) != (255, 0, 0)
