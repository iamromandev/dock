"""Moving pixels and colours between ICC profiles. A missing profile means sRGB."""

import io

from PIL import Image, ImageCms


def profile(data):
    """The ImageCms profile of ICC bytes, or built-in sRGB for None."""
    return ImageCms.ImageCmsProfile(io.BytesIO(data)) if data else ImageCms.createProfile("sRGB")


def convert(img, src, dst):
    """RGB `img` described by the ICC bytes `src` moved into the profile `dst` (None: sRGB), a new image; `img` itself when
    both are the same. A profile that cannot be used (damaged) leaves the pixels as they are."""
    if src == dst:
        return img
    try:
        out = ImageCms.profileToProfile(img, profile(src), profile(dst), outputMode="RGB")
    except (ImageCms.PyCMSError, OSError, ValueError):
        return img
    return out or img


def color(rgb, dst):
    """The sRGB colour `rgb` as the same colour in the profile `dst` (None: unchanged)."""
    if not dst:
        return rgb
    one = convert(Image.new("RGB", (1, 1), rgb), None, dst)
    return tuple(one.getpixel((0, 0)))
