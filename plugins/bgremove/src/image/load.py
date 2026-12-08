"""Opening the user's image safely: size limits before decoding, orientation, colour profile and mode."""

import dataclasses
import os

from PIL import Image, ImageOps

from plugkit.cancel import Failure

MAX_PIXELS = 50_000_000
MAX_FILE_BYTES = 100_000_000
MIN_SIDE = 64
ANIMATED_FORMATS = ("GIF", "WEBP", "PNG")  # PNG: APNG
PROFILE_MODES = ("RGB", "RGBA", "P", "PA")  # an ICC profile of a gray or CMYK image does not describe RGB


@dataclasses.dataclass
class Loaded:
    img: Image.Image  # RGB, upright
    icc: bytes | None  # the colour profile to write back, if it still applies
    warnings: list[str]


def to_rgb(img):
    """`img` as 8-bit RGB, an image with transparency flattened onto white. 16-bit gray (I;16*), 32-bit integer (I) and float (F) images are scaled to 8 bits first,
    since convert("RGB") clips them (a 16-bit PNG would turn all white): I;16* by dividing by 256, I and F by their
    own range."""
    if img.mode.startswith("I;16"):
        img = img.point(lambda v: v / 256, "L") if img.mode == "I;16" else img.convert("I").point(lambda v: v / 256, "L")
    elif img.mode in ("I", "F"):
        lo, hi = img.getextrema()
        scale = 255 / (hi - lo) if hi > lo else 0
        img = img.point(lambda v: (v - lo) * scale, "L")
    if "A" in img.getbands() or img.mode in ("RGBa", "La") or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")  # flattened on white: a transparent pixel would otherwise show its hidden colour
        out = Image.new("RGB", rgba.size, (255, 255, 255))
        out.paste(rgba, mask=rgba.getchannel("A"))
        return out
    return img.convert("RGB")


def open_image(path):
    """The image at `path` as a Loaded. Raises Failure for an unreadable image, one over 50 megapixels or 100 MB, or
    one under 64 px on a side."""
    try:
        size = os.path.getsize(path)
    except OSError as e:
        raise Failure(f"bgremove: cannot read the image: {e.strerror or e}") from None
    if size > MAX_FILE_BYTES:
        raise Failure(f"bgremove: the image is {size / 1e6:.0f} MB, over the {MAX_FILE_BYTES // 1_000_000} MB limit")
    warnings: list[str] = []
    try:
        img = Image.open(path)
    except Image.DecompressionBombError:
        raise Failure("bgremove: the image is too large (a decompression bomb?)") from None
    except (OSError, ValueError, SyntaxError):
        raise Failure("bgremove: the file is not a readable PNG, JPEG or WebP image") from None
    with img:
        w, h = img.size
        if w * h > MAX_PIXELS:
            raise Failure(f"bgremove: the image is {w * h / 1e6:.0f} megapixels, over the {MAX_PIXELS // 1_000_000} megapixel limit")
        if min(w, h) < MIN_SIDE:
            raise Failure(f"bgremove: the image is {w}x{h}, under {MIN_SIDE} px on a side")
        if getattr(img, "n_frames", 1) > 1:
            img.seek(0)
            if img.format in ANIMATED_FORMATS:  # an MPO is two photos of one shot, not an animation
                warnings.append("the image is animated; only its first frame was used")
        mode = img.mode
        icc = img.info.get("icc_profile")
        try:
            img.load()
            # Memory at 50 MP (RGB is 150 MB): transposing in place frees the old pixels as it goes, so the
            # peak is two copies (the image and its RGB conversion, 300 MB), not three (original, transposed, RGB).
            ImageOps.exif_transpose(img, in_place=True)
            rgb = to_rgb(img)
        except Image.DecompressionBombError:
            raise Failure("bgremove: the image is too large (a decompression bomb?)") from None
        except (OSError, ValueError, SyntaxError):
            raise Failure("bgremove: the image is damaged and cannot be decoded") from None
    if mode == "CMYK":
        warnings.append("the CMYK image was converted to RGB without its colour profile")
    if mode not in PROFILE_MODES:
        icc = None
    return Loaded(rgb, icc, warnings)
