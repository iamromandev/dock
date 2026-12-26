"""The small numbers two pictures are compared by, and the thumbnail for the page. `img` is upright sRGB of at most
1,024 pixels a side."""

import io
import math

from PIL import Image, ImageMath

SIDE, QUALITY, MAX_THUMBNAIL = 320, 72, 28_000  # pixels, JPEG quality, bytes
BOX = Image.Resampling.BOX


def measures(img):
    gray = img.convert("L")
    small = gray.resize((16, 16), BOX)
    colours = img.resize((16, 16), BOX).getextrema()
    return {
        "bits": _darker(gray, 1, 0) + _darker(gray, 0, 1),
        "gray": small.tobytes(),
        "tone": img.convert("YCbCr").resize((4, 4), BOX).tobytes(),
        "flat": all(high - low < 12 for low, high in colours),
        "sharp": math.floor(math.log(_edges(gray) + 1) / math.log(1.5)),
    }


def _darker(gray, right, down):
    """256 bits: whether each pixel of 16 x 16 is darker than the one `right` or `down` of it."""
    width = 16 + right
    data = gray.resize((width, 16 + down), BOX).tobytes()
    step = right + down * width
    bits = 0
    for y in range(16):
        for x in range(16):
            at = y * width + x
            bits = bits << 1 | (data[at] < data[at + step])
    return bits.to_bytes(32)


def _edges(gray):
    """The variance of the Laplacian. By hand, since Pillow's filters clip what they make to 0-255."""
    width, height = gray.size
    if width < 3 or height < 3:
        return 0

    def moved(x, y):
        return gray.crop((1 + x, 1 + y, width - 1 + x, height - 1 + y))

    made = ImageMath.lambda_eval(
        lambda a: a["int"](a["l"]) + a["r"] + a["u"] + a["d"] - a["int"](a["c"]) * 4,
        c=moved(0, 0), l=moved(-1, 0), r=moved(1, 0), u=moved(0, -1), d=moved(0, 1))
    values = made.get_flattened_data()
    mean = sum(values) / len(values)
    return max(math.sumprod(values, values) / len(values) - mean * mean, 0)


def thumbnail(img):
    """A JPEG of at most 320 pixels a side and 28,000 bytes, with nothing of the file's own data."""
    side = SIDE
    while True:
        small = img.copy()
        small.thumbnail((side, side))
        small.info.clear()  # Pillow would write a comment from there into the new file
        for quality in (QUALITY, 60, 48, 36):
            out = io.BytesIO()
            small.save(out, "JPEG", quality=quality)
            if out.tell() <= MAX_THUMBNAIL:
                return out.getvalue()
        side = side * 3 // 4
