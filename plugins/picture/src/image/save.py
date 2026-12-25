"""Writing an image: the output format, the quality, and a size limit."""

import io
import math

from PIL import Image, ImageFile, PngImagePlugin

from image.errors import Refused
from image.load import to_srgb

QUALITY = {
    "JPEG": {"high": 90, "medium": 78, "low": 60},
    "WEBP": {"high": 85, "medium": 75, "low": 55},
    "AVIF": {"high": 70, "medium": 55, "low": 40},
}
LOWEST, TRIES = 25, 6  # the search of `under`
GROWTH = 0.035  # how fast a file grows with each step of quality (as a power of e), before two sizes are known
LONGEST_SIDE = {"JPEG": 65_500, "WEBP": 16_383}  # what the encoders take
WEBP_FAST_FROM = 24_000_000  # pixels; above it, the usual method takes 8 times as long for about the same size
JPEG_SEGMENT = 65_533  # bytes of one block, its header included
EXIF_HEADER, XMP_HEADER = b"Exif\0\0", b"http://ns.adobe.com/xap/1.0/\0"
UNWRITABLE = {"HEIC": "JPEG", "TIFF": "PNG"}  # input formats that are only read, and what they become


def target(source_format, action, to):
    """The output format: the chosen one, JPEG for `convert`, else the input's own if it can be written."""
    if to:
        return to
    return "JPEG" if action == "convert" else UNWRITABLE.get(source_format, source_format)


def encode(img, format, *, quality, under=None, below=None, profile=None, exif=None, xmp=None, quality_given=False,
           halved=False):
    """`img` as the bytes of a file, and notes. The file holds the profile, EXIF and XMP given here and nothing else.
    `quality` is low, medium or high; `under` is a limit in bytes that lowers it as far as needed. `below` is the size
    of the original that the file has to stay under. `halved`: the original held its colour at half the size, so a JPEG
    needs no more. Raises Refused."""
    if max(img.size) > LONGEST_SIDE.get(format, math.inf):
        raise Refused("pixels")
    try:
        img, notes = _clean(img), []
        if format == "JPEG" and img.mode == "RGBA":
            img = _on_white(img, notes)
        if format == "WEBP" and img.mode == "L" and profile:  # WEBP has no gray, so a gray profile would not fit
            img, profile = to_srgb(img, profile), None
        options = _options(img, format, profile, exif, xmp, notes)
        if format == "JPEG" and halved:
            options["subsampling"] = 2
        if format == "PNG" and quality_given:
            notes.append("quality")
        return _within(img, format, options, quality, under, below), notes
    except MemoryError:
        raise Refused("memory") from None
    except (RuntimeError, OSError, ValueError) as e:
        if format == "AVIF" or "memory" in str(e).lower():  # how the AVIF encoder says that it ran out of it
            raise Refused("memory") from None
        raise


def _clean(img):
    """`img` without anything its file left on it: Pillow writes a comment, a profile or a see-through colour from there
    unasked, and would save another picture of a file that holds several."""
    if img.info or type(img) is not Image.Image:
        img = img.copy()
        img.info.clear()
    return img


def _on_white(img, notes):
    alpha = img.getchannel("A")
    if alpha.getextrema()[0] == 255:
        return img.convert("RGB")
    notes.append("white")
    out = Image.new("RGB", img.size, (255, 255, 255))
    out.paste(img, mask=alpha)
    return out


def _options(img, format, profile, exif, xmp, notes):
    options: dict = {}
    if profile:
        options["icc_profile"] = profile
    if exif and not exif.startswith(EXIF_HEADER):
        exif = EXIF_HEADER + exif
    if format == "JPEG":
        fitting_exif = exif if exif and len(exif) <= JPEG_SEGMENT else None
        fitting_xmp = xmp if xmp and len(XMP_HEADER) + len(xmp) <= JPEG_SEGMENT else None
        if (exif and not fitting_exif) or (xmp and not fitting_xmp):
            notes.append("xmp")
        exif, xmp = fitting_exif, fitting_xmp
    if exif:
        options["exif"] = exif
    if xmp and format == "PNG":
        options["pnginfo"] = info = PngImagePlugin.PngInfo()
        info.add_itxt("XML:com.adobe.xmp", xmp.decode(errors="replace"))
    elif xmp:
        options["xmp"] = xmp
    if format in ("JPEG", "PNG"):
        options["optimize"] = True
    if format == "WEBP":
        options["method"] = 2 if img.width * img.height > WEBP_FAST_FROM else 4
    return options


def _within(img, format, options, quality, under, below):
    """The file, at the quality asked for or, with `under`, at the best one that fits."""
    limits = [limit for limit in (under, below and below - 1) if limit is not None]
    limit = min(limits, default=math.inf)
    if format == "PNG":
        data = _write(img, format, options)
    elif under is None:
        data = _write(img, format, options, QUALITY[format][quality])
    else:
        data = _best_fit(lambda step: _write(img, format, options, step), QUALITY[format][quality], limit)
    if len(data) <= limit:
        return data
    if under is None or limit < under:  # it is the original's size that is in the way
        raise Refused("already")
    raise Refused("under", reached=len(data))


def _best_fit(write, usual, limit):
    """The file of the largest quality tried that fits into `limit`, or else the one of the lowest quality. It is never
    better than `usual`, the quality without a limit: that would only make the file larger."""
    low, high, quality = LOWEST, usual, usual
    best, sizes = None, {}
    for left in reversed(range(TRIES)):
        data = write(quality)
        sizes[quality] = len(data)
        if len(data) <= limit:
            best, low = data, quality + 1
        else:
            high = quality - 1
        if low > high:
            break
        quality = LOWEST if best is None and left == 1 else _guess(sizes, limit, low, high)
    return best or data


def _guess(sizes, limit, low, high):
    """The next quality to try: where the sizes seen so far, which grow about exponentially, would meet the limit."""
    nearest, *others = sorted(sizes, key=lambda quality: abs(math.log(sizes[quality] / limit)))
    growth = math.log(sizes[others[0]] / sizes[nearest]) / (others[0] - nearest) if others else GROWTH
    if growth <= 0:
        growth = GROWTH
    return min(high, max(low, math.floor(nearest + math.log(limit / sizes[nearest]) / growth)))


def _write(img, format, options, quality=None):
    settings: dict = dict(options)
    if quality is not None:
        settings["quality"] = quality
        if format == "JPEG" and quality >= QUALITY["JPEG"]["high"]:
            settings.setdefault("subsampling", 0)
    out, block = io.BytesIO(), ImageFile.MAXBLOCK
    if format == "JPEG":
        # An optimized JPEG has to fit into one block, and Pillow's guess fails on a noisy photo. Pure noise at the
        # highest quality takes 2 bytes a pixel.
        ImageFile.MAXBLOCK = block + 3 * img.width * img.height + sum(
            len(settings.get(name, b"")) for name in ("exif", "xmp", "icc_profile"))
    try:
        img.save(out, format, **settings)
    finally:
        ImageFile.MAXBLOCK = block
    return out.getvalue()
