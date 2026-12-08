"""Putting a subject mask into an image: as its alpha channel (cutout) or over a new background.

Known limit: the alpha is straight, so soft edge pixels keep the colour of the old background and a halo can show on
a very different new background. Removing it needs an estimate of the foreground colour under the soft edge
(blur fusion), which needs per-pixel float maths that Pillow alone does not do cheaply (the plugin has no numpy), so
it is left out and documented in the README."""

import math

from PIL import Image, ImageFilter

BLUR_MAX_PIXELS = 4_000_000  # a larger image is blurred at a reduced scale


def fit_mask(img, mask):
    """`mask` as an L image of the size of `img` (BICUBIC when it has to be scaled)."""
    mask = mask.convert("L")
    if mask.size != img.size:
        mask = mask.resize(img.size, Image.Resampling.BICUBIC)
    return mask


def cutout(img, mask):
    """An RGBA copy of `img` whose alpha is `mask` (scaled with BICUBIC to the size of `img` if it differs).
    Memory: one conversion, so the only new full-size buffer is the RGBA result (4 bytes a pixel: 200 MB at
    50 MP) next to `img` (150 MB at 50 MP)."""
    out = img.convert("RGBA")
    out.putalpha(fit_mask(img, mask))
    return out


def over_color(img, mask, rgb):
    """The subject of `img` (RGB) over a plain colour."""
    return Image.composite(img, Image.new("RGB", img.size, rgb), fit_mask(img, mask))


def cover(bg, size):
    """`bg` scaled up or down, keeping its aspect, to fill `size` and cropped in the centre. The centred crop
    rectangle is worked out in source coordinates and resized once, so no image bigger than `size` is made (a
    64x10000 strip over 4000x3000 would otherwise be 4000x625000)."""
    w, h = size
    scale = max(w / bg.width, h / bg.height)
    cw, ch = w / scale, h / scale
    left, top = (bg.width - cw) / 2, (bg.height - ch) / 2
    return bg.resize(size, Image.Resampling.LANCZOS, box=(left, top, left + cw, top + ch))


def over_image(img, mask, bg):
    """The subject of `img` over `bg` (RGB), which is already the size of `img` (see `cover`)."""
    return Image.composite(img, bg, fit_mask(img, mask))


def blurred(img, radius):
    """`img` under a Gaussian blur. Above ~4 MP the blur runs on a reduced copy (radius scaled the same) and the
    result is scaled back up, which is much faster and looks the same for a blur."""
    if img.width * img.height <= BLUR_MAX_PIXELS:
        return img.filter(ImageFilter.GaussianBlur(radius))
    f = math.sqrt(BLUR_MAX_PIXELS / (img.width * img.height))
    small = img.resize((max(1, round(img.width * f)), max(1, round(img.height * f))), Image.Resampling.BILINEAR)
    small = small.filter(ImageFilter.GaussianBlur(radius * f))
    return small.resize(img.size, Image.Resampling.BICUBIC)


def over_blur(img, mask, radius):
    """The subject of `img` over a blurred copy of the image itself."""
    return Image.composite(img, blurred(img, radius), fit_mask(img, mask))
