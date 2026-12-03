"""images: one page per picture, sized to the picture at 72 dots per inch."""

import io
import warnings
import zlib

import pikepdf
from pikepdf import Dictionary, Name
from PIL import Image, ImageOps, UnidentifiedImageError

from pdf import doc
from plugkit import env
from plugkit.cancel import Failure

Image.MAX_IMAGE_PIXELS = 100_000_000
FORMATS = ("JPEG", "PNG", "WEBP", "BMP", "TIFF")
MAX_PAGE_POINTS = 14400  # the largest page size PDF viewers handle
ORIENTATION = 0x0112
JPEG_QUALITY = 90
DEFAULT_MAX_PICTURE_BYTES = 1 << 30  # raw pixel bytes of all the pictures of one run


def _flatten(pic):
    """RGB or L: transparency goes onto white, palettes and other modes are converted."""
    if pic.mode in ("RGBA", "LA", "PA", "RGBa", "La") or "transparency" in pic.info:
        rgba = pic.convert("RGBA")
        page = Image.new("RGB", rgba.size, (255, 255, 255))
        page.paste(rgba, mask=rgba.getchannel("A"))
        return page
    if pic.mode in ("L", "RGB"):
        return pic
    if pic.mode.startswith("I;16"):  # 16 bits a pixel: the top 8 bits (a plain convert clips everything to white)
        return pic.convert("I").point(lambda v: v * (1 / 256)).convert("L")
    if pic.mode in ("I", "F"):  # 32 bits: scaled so that the brightest pixel is white (floats up to 1 count as 0..1)
        top = pic.getextrema()[1]
        scale = 255 / top if top > 255 or (pic.mode == "F" and 0 < top <= 1) else 1
        return pic.point(lambda v: v * scale).convert("L")
    return pic.convert("L" if pic.mode == "1" else "RGB")


def load(name, ctx):
    """(width, height, color space, filter or None, data, extra dict) of the picture `name`."""
    shown = doc.clean(name, 100)
    fh, _ = doc.open_file(name, ctx)
    with fh:
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", Image.DecompressionBombWarning)
                pic = Image.open(fh)
                kind = "JPEG" if pic.format == "MPO" else pic.format  # a camera's multi-picture file starts with a JPEG
                if kind == "GIF":
                    raise Failure(f"pdf: {shown} is a gif; gif is not supported (use PNG or JPEG)")
                if kind not in FORMATS:
                    raise Failure(f"pdf: {shown} is not a supported image ({', '.join(FORMATS)})")
                upright = pic.getexif().get(ORIENTATION, 1) in (0, 1)
                if kind == "JPEG" and upright and pic.mode in ("L", "RGB", "CMYK"):
                    fh.seek(0)
                    data = fh.read()
                    space = {"L": Name.DeviceGray, "RGB": Name.DeviceRGB, "CMYK": Name.DeviceCMYK}[pic.mode]
                    extra = {"/Decode": [1, 0, 1, 0, 1, 0, 1, 0]} if pic.mode == "CMYK" and "adobe" in pic.info else {}
                    return pic.width, pic.height, space, Name.DCTDecode, data, extra
                pic = _flatten(ImageOps.exif_transpose(pic))
                space = Name.DeviceGray if pic.mode == "L" else Name.DeviceRGB
                if kind == "JPEG":
                    buf = io.BytesIO()
                    pic.save(buf, "JPEG", quality=JPEG_QUALITY)
                    return pic.width, pic.height, space, Name.DCTDecode, buf.getvalue(), {}
                return pic.width, pic.height, space, None, pic.tobytes(), {}
        except Failure:
            raise
        except UnidentifiedImageError:
            raise Failure(f"pdf: {shown} is not a supported image ({', '.join(FORMATS)})") from None
        except (OSError, ValueError, SyntaxError, Image.DecompressionBombError, Image.DecompressionBombWarning) as e:
            raise Failure(f"pdf: {shown} is not a readable image ({doc.clean(type(e).__name__)})") from None


def build(files, ctx, pages_limit, checkpoint):
    """A new document with one page per file; returns (document, [document])."""
    if len(files) > pages_limit:
        raise Failure(f"pdf: {len(files)} images would make more than {pages_limit} pages, "
                      f"over the limit DOCK_PDF_MAX_PAGES={pages_limit}")
    doc.check_total([doc.source(f, ctx)[1] for f in files])
    limit = env.positive_int("DOCK_PDF_MAX_PICTURE_BYTES", DEFAULT_MAX_PICTURE_BYTES)
    total = 0
    result = pikepdf.new()
    try:
        for name in files:
            checkpoint()
            width, height, space, kind, data, extra = load(name, ctx)
            if kind is None:  # raw pixels: counted against the limit, then stored deflated
                total += len(data)
                if total > limit:
                    raise Failure(f"pdf: the pictures hold over {limit} bytes of pixels, over the limit "
                                  f"DOCK_PDF_MAX_PICTURE_BYTES={limit}")
                data, kind = zlib.compress(data), Name.FlateDecode
            scale = min(1.0, MAX_PAGE_POINTS / max(width, height))
            page = result.add_blank_page(page_size=(width * scale, height * scale))
            image = result.make_stream(data)
            image.Type, image.Subtype, image.Width, image.Height = Name.XObject, Name.Image, width, height
            image.ColorSpace, image.BitsPerComponent = space, 8
            if kind is not None:
                image.Filter = kind
            for key, value in extra.items():
                image[key] = pikepdf.Array(value)
            page.Resources = Dictionary(XObject=Dictionary(Im0=image))
            page.Contents = result.make_stream(f"q {width * scale:.3f} 0 0 {height * scale:.3f} 0 0 cm /Im0 Do Q".encode())
    except BaseException:
        result.close()
        raise
    return result, [result]
