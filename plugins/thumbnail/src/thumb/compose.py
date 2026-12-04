"""Fitting the generated picture to the exact size and drawing the title on it with the bundled DejaVu Sans Bold."""

import io
import unicodedata
import warnings
from functools import cache
from pathlib import Path

from fontTools.ttLib import TTFont
from PIL import Image, ImageDraw, ImageFont

from plugkit.cancel import Failure

FONT = Path(__file__).resolve().parent.parent / "fonts" / "DejaVuSans-Bold.ttf"
# format -> (size to generate, final size): the image server wants multiples of 16
SIZES = {
    "youtube": ((1280, 720), (1280, 720)),
    "square": ((1088, 1088), (1080, 1080)),
    "vertical": ((1088, 1936), (1080, 1920)),
}
MAX_PIXELS = 8_000_000
START, STEP, MIN = 0.11, 0.04, 0.04  # font size as a share of the height
WIDTH_SHARE = 0.9
MAX_LINES = 3
OVERLAY_ALPHA = round(0.55 * 255)
STROKE_SHARE = 0.06  # of the font size
PAD_SHARE = 0.4  # of the font size
LINE_SHARE = 1.2  # of the font size
BOTTOM = 0.92  # block bottom, share of the height (youtube, square)
VERTICAL_CENTRE = 0.30
ELLIPSIS = "…"


MODES = {"RGB", "RGBA", "L", "LA", "P", "1"}
# Pillow here has no raqm, so only scripts drawn left to right one glyph per character render correctly: Latin
# (with extensions), Greek, Cyrillic, combining marks, general punctuation, currency, letterlike symbols, arrows,
# maths, technical and miscellaneous symbols and dingbats. Everything else (Arabic, Hebrew, Indic, Thai ...) is out.
ALLOWED = (
    (0x0020, 0x024F), (0x0250, 0x02FF), (0x0300, 0x036F), (0x0370, 0x03FF), (0x0400, 0x052F), (0x1E00, 0x1FFF),
    (0x2000, 0x206F), (0x20A0, 0x20CF), (0x2100, 0x214F), (0x2190, 0x23FF), (0x25A0, 0x27BF),
)


def fit(data, generated, final):
    """The PNG `data` as an RGB image: it must be a PNG of exactly `generated` pixels; its centre is cropped to the
    aspect of `final` and resized to it with LANCZOS. Raises Failure."""
    # MAX_IMAGE_PIXELS and the warning filters are process-global; that is safe because one worker runs at a time
    old = Image.MAX_IMAGE_PIXELS
    Image.MAX_IMAGE_PIXELS = MAX_PIXELS
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error")  # a decompression bomb warning is a refusal too
            with Image.open(io.BytesIO(data), formats=["PNG"]) as im:
                if im.size != tuple(generated):
                    raise Failure(f"the image server sent a picture of the wrong size ({im.width}x{im.height})")
                if im.mode not in MODES:
                    raise Failure("the image server sent a picture in an unexpected format")
                img = im.convert("RGB")  # alpha is flattened by dropping it
    except Failure:
        raise
    except (Image.DecompressionBombError, Image.DecompressionBombWarning):
        # above MAX_PIXELS Pillow warns (an error here), above twice that it raises: both are a refusal
        raise Failure("the image server sent a picture that is too large") from None
    except Exception:
        raise Failure("the image server sent data that is not a valid PNG") from None
    finally:
        Image.MAX_IMAGE_PIXELS = old
    width, height = final
    left, top = (img.width - width) // 2, (img.height - height) // 2
    if (img.width, img.height) != (width, height):
        # the generated size is never smaller than the final one, so this is a crop of the centre
        img = img.crop((left, top, left + width, top + height))
    return img


@cache
def font(size):
    return ImageFont.truetype(str(FONT), size)


@cache
def cmap():
    return frozenset(TTFont(FONT).getBestCmap() or ())


def can_draw(text):
    """True when the font has a glyph for every printable character of `text` and each one is in ALLOWED and not
    right-to-left (R, AL, AN): both would be drawn reversed or unjoined without raqm."""
    glyphs = cmap()
    return all(
        ord(c) in glyphs and unicodedata.bidirectional(c) not in ("R", "AL", "AN")
        and any(lo <= ord(c) <= hi for lo, hi in ALLOWED)
        for c in text if c.isprintable())


def split(text, f, limit, stroke):
    """Greedy word wrap into lines no wider than `limit`; with `hard` words are not broken here."""
    def width(s):
        return f.getlength(s) + 2 * stroke

    lines: list[str] = []
    line = ""
    for word in text.split():
        trial = f"{line} {word}" if line else word
        if width(trial) <= limit:
            line = trial
            continue
        if line:
            lines.append(line)
        line = word
    if line:
        lines.append(line)
    return lines


def clusters(line):
    """The characters of `line`, each with the combining marks that follow it."""
    out: list[str] = []
    for ch in line:
        if out and unicodedata.combining(ch):
            out[-1] += ch
        else:
            out.append(ch)
    return out


def broken(lines, f, limit, stroke):
    """The lines with any line wider than `limit` broken by characters."""
    out: list[str] = []
    for line in lines:
        piece = ""
        for ch in clusters(line):
            if piece and f.getlength(piece + ch) + 2 * stroke > limit:
                out.append(piece)
                piece = ch
            else:
                piece += ch
        out.append(piece)
    return out


def truncated(lines, f, limit, stroke):
    """At most MAX_LINES lines, the last one ending in an ellipsis when text was cut."""
    if len(lines) <= MAX_LINES:
        return lines
    last = " ".join(lines[MAX_LINES - 1:])
    while last and f.getlength(last + ELLIPSIS) + 2 * stroke > limit:
        last = last[:-1]
    if last and unicodedata.combining(last[-1]):
        while last and unicodedata.combining(last[-1]):
            last = last[:-1]
        last = last[:-1]  # the base whose marks were cut
    return [*lines[:MAX_LINES - 1], last.rstrip() + ELLIPSIS]


def wrap(title, final):
    """(font, lines): the biggest font from 11% of the height, in steps of 4% down to 4%, at which the title wraps
    on words into at most 3 lines within 90% of the width. At the smallest size words are broken to fit."""
    width, height = final
    limit = WIDTH_SHARE * width
    sizes, share = [], START
    while share > MIN + 1e-9:
        sizes.append(round(share * height))
        share -= STEP
    sizes.append(round(MIN * height))
    for size in sizes:
        f = font(size)
        stroke = round(STROKE_SHARE * size)
        lines = split(title, f, limit, stroke)
        if len(lines) <= MAX_LINES and all(f.getlength(x) + 2 * stroke <= limit for x in lines):
            return f, lines
    f = font(sizes[-1])
    stroke = round(STROKE_SHARE * sizes[-1])
    return f, truncated(broken(split(title, f, limit, stroke), f, limit, stroke), f, limit, stroke)


def draw(img, title, fmt):
    """A copy of `img` with a translucent black band behind the title in white with a black stroke."""
    width, height = img.size
    f, lines = wrap(title, (width, height))
    size = f.size
    stroke = round(STROKE_SHARE * size)
    pad = round(PAD_SHARE * size)
    line_h = round(LINE_SHARE * size)
    widest = max(f.getlength(x) for x in lines)
    # the real ink: from the top of the first line to the bottom of the last, measured from the baseline ("ls")
    ink_top = min(f.getbbox(line, anchor="ls", stroke_width=stroke)[1] for line in lines[:1])
    ink_bottom = (len(lines) - 1) * line_h + max(f.getbbox(line, anchor="ls", stroke_width=stroke)[3]
                                                 for line in lines[-1:])
    block_h = ink_bottom - ink_top
    bottom = BOTTOM * height if fmt != "vertical" else VERTICAL_CENTRE * height + block_h / 2
    top = round(bottom - block_h)  # top of the ink
    baseline = top - ink_top
    left = round((width - widest) / 2)
    out = img.convert("RGBA")
    overlay = Image.new("RGBA", out.size, (0, 0, 0, 0))
    box = (left - pad, top - pad, round(left + widest) + pad, top + block_h + pad)
    ImageDraw.Draw(overlay).rectangle(box, fill=(0, 0, 0, OVERLAY_ALPHA))
    out = Image.alpha_composite(out, overlay)
    pen = ImageDraw.Draw(out)
    for n, line in enumerate(lines):
        x = (width - f.getlength(line)) / 2
        pen.text((x, baseline + n * line_h), line, font=f, anchor="ls", fill="white", stroke_width=stroke, stroke_fill="black")
    return out.convert("RGB")


def encode(img):
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()
