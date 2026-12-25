"""Opening an untrusted image: limits before decoding, then upright, in a plain mode and free of the file's own data."""

import contextlib
import dataclasses
import io

import pillow_heif
from PIL import Image, ImageCms, ImageOps, JpegImagePlugin, TiffImagePlugin

from image import boxes, colour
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
NAMES = {"HEIF": "HEIC", "MPO": "JPEG"}  # MPO: a JPEG with a second picture behind it, as many phones write
STILLS = ("HEIF", "MPO")  # several pictures in one of these are extras of one photo, not frames

MOST_PICTURES = 10  # of an MPO file, looked at for a location

GRAY_STEPS = {"L;2": 85, "L;4": 17}  # Pillow stretches such gray to 0-255, but not the value that is see-through

EXIF_IFD, GPS_IFD, ORIENTATION = 0x8769, 0x8825, 0x0112
BITS_PER_SAMPLE, REDUCED, DNG_VERSION = 258, 254, 50706
PHOTOMETRIC, SAMPLE_FORMAT = 262, 339
NEEDED = ((256,), (257,), (PHOTOMETRIC,), (273, 324))  # tags of a TIFF that is whole: one of each group
# A TIFF's own tags double as its EXIF. Only those that describe the photo are EXIF; the others say how the pixels lie
# in that file, or hold a block that is handed over separately (XMP, the profile).
PHOTO_TAGS = {
    269, 270, 271, 272, ORIENTATION, 282, 283, 296, 305, 306, 315, 316, 33432, EXIF_IFD, GPS_IFD, *range(40091, 40096),
}


@dataclasses.dataclass(frozen=True)
class Header:
    format: str  # HEIC JPEG PNG WEBP TIFF AVIF
    width: int  # as the picture is seen
    height: int
    exif: Image.Exif  # of a TIFF: all its tags
    xmp: bytes | None
    others: list[tuple[Image.Exif, bytes | None]]  # the EXIF and XMP of the further pictures behind a JPEG


@dataclasses.dataclass(frozen=True)
class Loaded:
    img: Image.Image  # upright, mode L, RGB or RGBA, with an empty `info`
    format: str
    profile: bytes | None  # the colour profile, if it describes `img`
    exif: Image.Exif
    xmp: bytes | None
    notes: list[str]
    mark: int  # the rotation mark the picture was turned by
    halved: bool  # its colour was stored at half the size (4:2:0)


def header(file):
    """What `info` shows about the image in `file`, an open binary file. Only a PNG is decoded: its EXIF and XMP can come
    after the pixels."""
    with _decoding(), _open(file) as img:
        if img.format == "PNG":
            img.load()
        exif = _exif(img)
        width, height = img.size
        sized_upright = img.format == "HEIF" or (img.format == "TIFF" and ORIENTATION in img.tag_v2)
        if exif.get(ORIENTATION) in (5, 6, 7, 8) and not sized_upright:
            width, height = height, width
        name, xmp, others = NAMES.get(img.format, img.format), _xmp(img), []
        if img.format == "MPO":
            for number in range(1, min(img.n_frames, MOST_PICTURES)):
                img.seek(number)
                others.append((_exif(img), _xmp(img)))
        return Header(name, width, height, exif, xmp, others)


def read(file):
    """The image in `file`, an open binary file, ready to be changed and saved. Raises Refused."""
    with _decoding(), _open(file) as img:
        deep = _is_deep(img)
        said = None if img.info.get("icc_profile") else colour.described(img, file)
        if img.format == "PNG" and "transparency" in img.info and img.tile[0].args in GRAY_STEPS:
            img.info["transparency"] *= GRAY_STEPS[img.tile[0].args]
        img.load()
        exif = _exif(img)
        mark = _upright(img, exif)
        profile, xmp, notes = img.info.get("icc_profile"), _xmp(img), []
        halved = _is_halved(img, file)
        if deep:
            notes.append("bits")
        if img.mode == "CMYK":
            notes.append("cmyk")
            plain, profile = to_srgb(img, profile), None
        elif _fits(profile, "L") and _is_gray(img):
            plain = _gray(_plain(img, deep), profile)
        else:
            plain = _plain(img, deep)
        if img.format == "TIFF":
            _only(exif, PHOTO_TAGS)
            exif.bigtiff = False  # it is written into other formats, which only know the classic layout
        plain.info.clear()
        if not _fits(profile, plain.mode):
            profile = None
        if said:
            made, lost = colour.profile(said)
            profile = made if _fits(made, plain.mode) else None
            if lost:
                notes.append("colour")
        return Loaded(plain, NAMES.get(img.format, img.format), profile, exif, xmp, notes, mark, halved)


def to_srgb(img, profile):
    """`img` as RGB, through its own colour profile if that can be used."""
    if profile:
        try:
            source = ImageCms.ImageCmsProfile(io.BytesIO(profile))
            return ImageCms.profileToProfile(img, source, ImageCms.createProfile("sRGB"), outputMode="RGB")
        except (ImageCms.PyCMSError, OSError, ValueError, TypeError):
            pass
    return img.convert("RGB")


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


def _is_halved(img, file):
    """Whether the file holds the colour at half the size, both ways (4:2:0)."""
    if img.format == "HEIF":
        return img.info.get("chroma") == 420
    if img.format in ("JPEG", "MPO"):
        return JpegImagePlugin.get_sampling(img) == 2
    if img.format not in ("WEBP", "AVIF"):
        return False
    file.seek(0)
    data = file.read()
    if img.format == "AVIF":
        return boxes.is_halved(data)
    at = 12
    while at + 8 <= len(data) and data[at:at + 4] != b"VP8L":  # the chunk of a picture without loss
        if data[at:at + 4] == b"VP8 ":
            return True
        size = int.from_bytes(data[at + 4:at + 8], "little")
        at += 8 + size + size % 2
    return False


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


def _gray(plain, profile):
    """A gray image that its profile for gray still fits: one that isn't in mode L gets the look of the profile."""
    if plain.mode == "L":
        return plain
    gray, alpha = plain.convert("L"), plain.getchannel("A") if plain.mode == "RGBA" else None
    del plain
    gray = to_srgb(gray, profile)
    if alpha:
        gray.putalpha(alpha)
    return gray


def _upright(img, exif):
    """Turns `img` by its rotation mark, which is the answer. `exif` loses the mark, and is never written again here: one
    value of the wrong type in it would stop the whole picture."""
    if img.format == "HEIF":  # the decoder has done it
        return 1
    mark = exif.get(ORIENTATION, 1)
    for name in ("exif", "Raw profile type exif"):
        img.info.pop(name, None)
    ImageOps.exif_transpose(img, in_place=True)
    return mark if mark in range(2, 9) else 1


def _fits(profile, mode):
    return bool(profile) and profile[16:20] == (b"GRAY" if mode == "L" else b"RGB ")


def _exif(img):
    """The image's EXIF with its parts read, empty if it is broken: the picture can still be fine."""
    unasked = img.info.pop("xmp", None) if img.format in ("HEIF", "AVIF") else None
    try:  # Pillow looks for a rotation mark in the XMP too, which doesn't count in those two
        exif = img.getexif()
        exif.get(ORIENTATION)
    except MemoryError:
        raise
    except Exception:
        exif = img.getexif()  # the same object again, half filled
        exif.load(b"")
        return exif
    finally:
        if unasked is not None:
            img.info["xmp"] = unasked
    for part in (EXIF_IFD, GPS_IFD):  # now, while the file is open
        try:
            exif.get_ifd(part)
        except MemoryError:
            raise
        except Exception:
            pass
    return exif


def _only(exif, tags):
    for tag in set(exif) - tags:
        del exif[tag]


def _xmp(img):
    xmp = img.info.get("xmp")
    if isinstance(xmp, str):
        xmp = xmp.encode()
    return xmp if isinstance(xmp, bytes) and xmp else None
