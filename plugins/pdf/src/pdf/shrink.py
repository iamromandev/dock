"""compress: downsample and recompress the big images of a document. Anything unusual (a mask, a color space other
than RGB or gray, an image drawn where its size is not known) is skipped and never altered."""

import io
import math
import warnings
import zlib

import pikepdf
from PIL import Image

from pdf import doc
from plugkit.cancel import Failure

MAX_PIXELS = 100_000_000
Image.MAX_IMAGE_PIXELS = MAX_PIXELS

# level -> (JPEG quality, most dots per inch an image keeps)
LEVELS = {"low": (55, 100), "medium": (72, 150), "high": (85, 220)}
DEFAULT_LEVEL = "medium"
SKIP_FILTERS = {"/JBIG2Decode", "/CCITTFaxDecode", "/JPXDecode"}


def level_of(text):
    level = DEFAULT_LEVEL if text is None else text.lower()
    if level not in LEVELS:
        raise Failure(f"pdf: --quality must be one of {', '.join(LEVELS)}", -32602)
    return level


def _mul(m, n):
    """The matrix product m x n of two PDF matrices (a b c d e f)."""
    return (m[0] * n[0] + m[1] * n[2], m[0] * n[1] + m[1] * n[3],
            m[2] * n[0] + m[3] * n[2], m[2] * n[1] + m[3] * n[3],
            m[4] * n[0] + m[5] * n[2] + n[4], m[4] * n[1] + m[5] * n[3] + n[5])


def _images_in(resources, seen, checkpoint):
    """Every image object reachable through the Form XObjects of `resources`. Each form is walked once (`seen` holds
    the ones already walked, across calls), so forms that draw each other many times cost no more than once each."""
    found, todo = [], [resources]
    while todo:
        current = todo.pop()
        xobjects = current.get("/XObject") if current is not None else None
        if xobjects is None:
            continue
        checkpoint()
        for item in xobjects.values():
            kind = item.get("/Subtype")
            if kind == "/Image":
                found.append(item)
            elif kind == "/Form" and item.objgen not in seen:
                seen.add(item.objgen)
                todo.append(item.get("/Resources"))
    return found


def placements(pdf, checkpoint=lambda: None):
    """({objgen: (image, dpi)}, {objgen}): the images drawn straight on a page with the highest resolution they are
    drawn at, and the images some Form XObject also draws (their size there is not known)."""
    used, shared, seen = {}, set(), set()
    for page in pdf.pages:
        checkpoint()
        resources = page.obj.get("/Resources")
        xobjects = resources.get("/XObject") if resources is not None else None
        if xobjects is None:
            continue
        try:
            contents = page.obj.get("/Contents")
            streams = [] if contents is None else list(contents) if isinstance(contents, pikepdf.Array) else [contents]
            if not all(doc._small(s) for s in streams):
                raise ValueError("content stream too big")
            ops = pikepdf.parse_content_stream(page)
        except (pikepdf.PdfError, ValueError, TypeError):
            shared.update(i.objgen for i in _images_in(resources, seen, checkpoint))
            continue
        ctm, stack = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0), []
        for op in ops:
            name = str(op.operator)
            try:
                if name == "q":
                    stack.append(ctm)
                elif name == "Q" and stack:
                    ctm = stack.pop()
                elif name == "cm":
                    ctm = _mul(tuple(float(x) for x in op.operands), ctm)
                elif name == "Do":
                    item = xobjects.get(str(op.operands[0]))
                    if item is None:
                        continue
                    if item.get("/Subtype") == "/Form":
                        if item.objgen not in seen:
                            seen.add(item.objgen)
                            shared.update(i.objgen for i in _images_in(item.get("/Resources"), seen, checkpoint))
                    elif item.get("/Subtype") == "/Image":
                        wide, high = math.hypot(ctm[0], ctm[1]), math.hypot(ctm[2], ctm[3])
                        if wide > 0 and high > 0:
                            dpi = max(int(item["/Width"]) / wide * 72, int(item["/Height"]) / high * 72)
                            old = used.get(item.objgen)
                            used[item.objgen] = (item, max(dpi, old[1]) if old else dpi)
                        else:
                            shared.add(item.objgen)
            except (ValueError, TypeError, IndexError, KeyError, AttributeError, pikepdf.PdfError):
                continue
    return used, shared


def _channels(image):
    """1 (gray) or 3 (RGB) for a plain or ICC-based color space, None for anything else."""
    space = image.get("/ColorSpace")
    if space == "/DeviceGray":
        return 1
    if space == "/DeviceRGB":
        return 3
    if isinstance(space, pikepdf.Array) and len(space) == 2 and space[0] == "/ICCBased":
        n = space[1].get("/N")
        return int(n) if n in (1, 3) else None
    return None


def _filters(image):
    kind = image.get("/Filter")
    if kind is None:
        return []
    return [str(k) for k in kind] if isinstance(kind, pikepdf.Array) else [str(kind)]


def skippable(image):
    """True for an image compress must leave alone."""
    if any(key in image for key in ("/SMask", "/Mask", "/Decode")) or image.get("/ImageMask") is True:
        return True
    if image.get("/BitsPerComponent") != 8 or _channels(image) is None:
        return True
    if SKIP_FILTERS & set(_filters(image)):
        return True
    width, height = int(image["/Width"]), int(image["/Height"])
    if width * height > MAX_PIXELS:
        return True
    return not _decodes_small(image, width, height)


def _decodes_small(image, width, height):
    """True for an image whose data cannot inflate far past its pixels: only plain, Flate or JPEG data is accepted, and
    a Flate stream is inflated up to one byte past the size its pixels need (a PNG predictor adds one byte per row)."""
    kinds = _filters(image)
    if kinds not in ([], ["/FlateDecode"], ["/DCTDecode"]):
        return False
    if kinds != ["/FlateDecode"]:
        return True
    limit = width * height * _channels(image) + height + 1024
    try:
        return len(zlib.decompressobj().decompress(image.read_raw_bytes(), limit + 1)) <= limit
    except (zlib.error, pikepdf.PdfError):
        return False


def _recompress(image, dpi, quality, max_dpi):
    """Replaces the image's data with a smaller JPEG; False when it would not be smaller."""
    channels = _channels(image)
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        pic = pikepdf.PdfImage(image).as_pil_image()
        pic = pic.convert("L" if channels == 1 else "RGB")
        if dpi > max_dpi:
            factor = max_dpi / dpi
            pic = pic.resize((max(1, round(pic.width * factor)), max(1, round(pic.height * factor))), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        pic.save(buf, "JPEG", quality=quality, optimize=True)
    data = buf.getvalue()
    if len(data) >= len(image.read_raw_bytes()):
        return False
    image.write(data, filter=pikepdf.Name.DCTDecode, decode_parms=None)
    image.Width, image.Height, image.BitsPerComponent = pic.width, pic.height, 8
    return True


def shrink(pdf, level, checkpoint):
    """Recompresses the document's images in place; returns (done, skipped, kept): images made smaller, images left
    alone as unusual, and images whose recompressed form was not smaller."""
    quality, max_dpi = LEVELS[level]
    used, shared = placements(pdf, checkpoint)
    done = skipped = kept = 0
    for objgen, (image, dpi) in used.items():
        checkpoint()
        try:
            if objgen in shared or skippable(image):
                skipped += 1
                continue
            if _recompress(image, dpi, quality, max_dpi):
                done += 1
            else:
                kept += 1
        except MemoryError:
            raise
        except Exception:
            skipped += 1
    return done, skipped, kept
