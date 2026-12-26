"""Opening an untrusted image: limits before decoding, then small, upright, on white, in sRGB and free of the file's own
data. Carried over from the describe plugin's module of the same name, which is reduced from the picture plugin's: a
fix in one has to be made in the others."""

import contextlib
import io
from dataclasses import dataclass

import pillow_heif
from PIL import Image, ImageCms, TiffImagePlugin

from image import boxes
from image.errors import Refused

MAX_PIXELS = 100_000_000
Image.MAX_IMAGE_PIXELS = None  # `_open` checks the size itself, before anything is decoded
pillow_heif.register_heif_opener(thumbnails=False, depth_images=False, aux_images=False)

SIGNATURES = (
    (b"\xff\xd8\xff", "JPEG"), (b"\x89PNG\r\n\x1a\n", "PNG"),
    (b"II*\0", "TIFF"), (b"MM\0*", "TIFF"), (b"II+\0", "TIFF"), (b"MM\0+", "TIFF"),
)
HEIF_BRANDS = {b"heic", b"heix", b"heim", b"heis", b"hevc", b"hevx", b"hevm", b"hevs", b"mif1", b"msf1"}
FILM_BRANDS = {b"hevc", b"hevx", b"msf1"}  # pictures that follow each other in time
AVIF_BRANDS = {b"avif", b"avis"}
STILLS = ("HEIF", "MPO")  # several pictures in one of these are extras of one photo, not frames

GRAY_STEPS = {"L;2": 85, "L;4": 17}  # Pillow stretches such gray to 0-255, but not the value that is see-through

ORIENTATION, BITS_PER_SAMPLE, REDUCED, DNG_VERSION = 0x0112, 258, 254, 50706
PHOTOMETRIC, SAMPLE_FORMAT = 262, 339
NEEDED = ((256,), (257,), (PHOTOMETRIC,), (273, 324))  # tags of a TIFF that is whole: one of each group
TURNS = {  # rotation mark -> what makes the picture upright
    2: Image.Transpose.FLIP_LEFT_RIGHT, 3: Image.Transpose.ROTATE_180, 4: Image.Transpose.FLIP_TOP_BOTTOM,
    5: Image.Transpose.TRANSPOSE, 6: Image.Transpose.ROTATE_270, 7: Image.Transpose.TRANSVERSE,
    8: Image.Transpose.ROTATE_90,
}
SIDEWAYS = tuple(TURNS[mark] for mark in (5, 6, 7, 8))  # these swap width and height
EXIF_BLOCK, DATE_TAKEN = 0x8769, 0x9003
DATE_LENGTH = len("YYYY:MM:DD HH:MM:SS")


@dataclass(frozen=True)
class Loaded:
    img: Image.Image
    width: int  # of the full picture, the right way up
    height: int
    taken: str | None  # EXIF DateTimeOriginal, as the file has it


def read(file, most):
    """The image in `file`, an open binary file, as RGB with at most `most` pixels on its longest side, with its full
    size and date. Raises Refused."""
    with _decoding(), _open(file) as img:
        deep = _is_deep(img)
        if img.format == "PNG" and "transparency" in img.info and img.tile[0].args in GRAY_STEPS:
            img.info["transparency"] *= GRAY_STEPS[img.tile[0].args]
        img.load()
        turn, profile, gray = _turn(img), img.info.get("icc_profile"), _is_gray(img)
        width, height = img.size  # a HEIF file has been turned by the decoder
        if turn in SIDEWAYS:
            width, height = height, width
        taken = _taken(img)
        small = img.copy() if img.mode == "CMYK" else _plain(img, deep)
        small.thumbnail((most, most))  # first, so that the rest needs little time and memory
        if turn is not None:
            small = small.transpose(turn)
        small = _on_white(small)
        if gray:  # its profile only fits mode L, which transparency has turned into RGB
            small = small.convert("L")
        small = _to_srgb(small, profile)
        small.info.clear()  # Pillow would write a comment from there into the new file
        return Loaded(small, width, height, taken)


def _taken(img):
    """When the picture was taken, or None. EXIF that can't be read, or is no date, doesn't stop the picture."""
    try:
        value = img.getexif().get_ifd(EXIF_BLOCK).get(DATE_TAKEN)
    except MemoryError:
        raise
    except Exception:
        return None
    return value if isinstance(value, str) and len(value) <= DATE_LENGTH else None


@contextlib.contextmanager
def _decoding():
    """Any error of a decoder as Refused. They raise nearly every type on a broken file, so all are caught."""
    try:
        yield
    except Refused:
        raise
    except MemoryError:
        raise Refused("memory") from None
    except Exception as e:
        raise Refused("memory" if "memory" in str(e).lower() else "damaged") from None


def _open(file):
    format = _sniff(file)
    try:
        img = Image.open(file, formats=[format])
    except (OSError, SyntaxError, KeyError):
        if format == "TIFF" and _is_whole(file):  # but its pixels lie in a way that Pillow can't read
            raise Refused("format") from None
        raise
    tags = getattr(img, "tag_v2", {})  # only a TIFF has them
    if img.mode == "I" and tags.get(BITS_PER_SAMPLE) == (32,) and tags.get(SAMPLE_FORMAT, (1,)) == (1,):
        raise Refused("format")  # Pillow takes the upper half of these values for negative ones
    if DNG_VERSION in tags or tags.get(REDUCED, 0) & 1:
        raise Refused("format")  # a camera RAW file: what opens is only its small preview
    if img.width * img.height > MAX_PIXELS:
        raise Refused("pixels")
    if img.format not in STILLS and getattr(img, "n_frames", 1) > 1:
        raise Refused("frames")
    return img


def _is_whole(file):
    """Whether the list of tags of a TIFF can be read and has all that a picture needs."""
    file.seek(0)
    head = file.read(8)
    try:
        tags = TiffImagePlugin.ImageFileDirectory_v2(head + (file.read(8) if head[2:4] in (b"+\0", b"\0+") else b""))
        file.seek(tags.next)
        tags.load(file)
    except MemoryError:
        raise
    except Exception:
        return False
    return all(any(tag in tags for tag in group) for group in NEEDED)


def _sniff(file):
    """Pillow's name of the format, from the first bytes. A known format that then fails to open is a damaged image."""
    file.seek(0)
    head = file.read(64)
    file.seek(0)
    for signature, format in SIGNATURES:
        if head.startswith(signature):
            return format
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "WEBP"
    if head[4:8] == b"ftyp":
        major, end = head[8:12], int.from_bytes(head[:4])
        others = {head[at:at + 4] for at in range(16, min(end, len(head)), 4)}
        if major in AVIF_BRANDS or (major in (b"mif1", b"msf1") and others & AVIF_BRANDS):
            return "AVIF"
        if major in HEIF_BRANDS:
            film = major in FILM_BRANDS or boxes.is_film(file.read())
            file.seek(0)
            if film:
                raise Refused("frames")
            return "HEIF"
    raise Refused("format")


def _is_deep(img):
    """More than 8 bits per channel. Has to be asked before `load`, which turns most of these into 8 silently."""
    if img.mode.startswith("I") or img.mode == "F":
        return True
    if img.format == "TIFF":
        return max(img.tag_v2.get(BITS_PER_SAMPLE, (1,))) > 8
    if img.format == "PNG":
        return "16" in str(img.tile[0].args)
    return (img.info.get("bit_depth") or 8) > 8


def _plain(img, deep):
    """`img` as a new L, RGB or RGBA image. Values over 8 bits are scaled first, since `convert` would clip them."""
    clear = img.info.pop("transparency", None)  # the one colour, or the palette entries, that is see-through
    tags = getattr(img, "tag_v2", {})
    if deep and isinstance(clear, tuple):
        clear = tuple(v >> 8 for v in clear)
    if img.mode.startswith("I;16") or img.mode in ("I", "F"):
        if img.mode in ("I", "F"):  # these have no fixed white
            low, high = img.getextrema()
        else:
            low, high = 0, (1 << tags.get(BITS_PER_SAMPLE, (16,))[0]) - 1
            img = img if img.mode == "I;16" else img.convert("I")
        scale = 255 / (high - low) if high > low else 0
        if tags and tags.get(PHOTOMETRIC, 0) == 0:  # a TIFF in which white is 0; Pillow only knows it for 8 bits
            low, scale = high, -scale
        img = img.point(lambda v: (v - low) * scale + 0.5).convert("L")
        clear = int((clear - low) * scale + 0.5) if isinstance(clear, int) else None
    if clear is not None:
        img.info["transparency"] = clear
    if img.has_transparency_data:
        return img.convert("RGBA")
    return img.convert("L" if img.mode in ("1", "L") else "RGB")  # always a copy, no longer tied to the file


def _is_gray(img):
    return img.mode in ("1", "L", "LA", "I", "F") or img.mode.startswith("I;16")


def _turn(img):
    """What makes the decoded `img` upright, or None. EXIF that can't be read has no say: the picture can still be fine."""
    if img.format == "HEIF":  # the decoder has done it
        return None
    if img.format == "AVIF":  # Pillow looks for a rotation mark in the XMP too, which doesn't count there
        img.info.pop("xmp", None)
    try:
        return TURNS.get(img.getexif().get(ORIENTATION))
    except MemoryError:
        raise
    except Exception:
        return None


def _on_white(img):
    if img.mode != "RGBA":
        return img
    white = Image.new("RGB", img.size, "white")
    white.paste(img, mask=img.getchannel("A"))
    return white


def _to_srgb(img, profile):
    """`img` as RGB, through its own colour profile if that can be used."""
    if profile:
        try:
            source = ImageCms.ImageCmsProfile(io.BytesIO(profile))
            made = ImageCms.profileToProfile(img, source, ImageCms.createProfile("sRGB"), outputMode="RGB")
            if made is not None:
                return made
        except (ImageCms.PyCMSError, OSError, ValueError, TypeError):
            pass
    return img.convert("RGB")
