"""The inputs of a call, checked and turned into a Request. No file is touched here."""

import re
from dataclasses import dataclass
from decimal import Decimal

from plugkit.cancel import Failure
from plugkit.files import plain_name

USAGE = -32602
ACTIONS = ("info", "convert", "resize", "compress", "crop", "rotate", "strip")
SAVING = ("convert", "resize", "compress", "crop", "rotate")  # the actions that encode the picture anew
TAKEN_BY = {  # option -> the actions it belongs to
    "to": SAVING,
    "quality": SAVING,
    "under": SAVING,
    "keep-metadata": SAVING,
    "size": ("resize",),
    "enlarge": ("resize",),
    "shape": ("crop",),
    "box": ("crop",),
    "turn": ("rotate",),
    "out": (*SAVING, "strip"),
    "subfolders": ACTIONS,
}
FORMATS = {"jpg": "JPEG", "jpeg": "JPEG", "png": "PNG", "webp": "WEBP", "avif": "AVIF"}
NOT_WRITTEN = ("heic", "heif", "tif", "tiff", "gif")
QUALITIES = ("low", "medium", "high")
TURNS = (90, 180, 270)
MAX_SIDE = 100_000  # pixels; anything longer is a mistake
MAX_UNDER = 1_000_000_000  # bytes, the most one result may be
UNITS = {"": 1, "b": 1, "kb": 1000, "mb": 1000**2, "gb": 1000**3}

# the digit counts are bounded so that int() never meets an endless number
SIZE = re.compile(r"([0-9]{1,7})(?:x([0-9]{1,7})?)?|x([0-9]{1,7})", re.I)
UNDER = re.compile(r"([0-9]{1,12}(?:\.[0-9]{1,6})?) ?([kmg]?b)?", re.I)
SHAPE = re.compile(r"([0-9]{1,7}):([0-9]{1,7})")
BOX = re.compile(r"([0-9]{1,7}),([0-9]{1,7}),([0-9]{1,7}),([0-9]{1,7})")


@dataclass(frozen=True)
class Request:
    action: str  # one of ACTIONS
    names: tuple[str, ...]
    to: str | None  # "JPEG" "PNG" "WEBP" "AVIF"
    quality: str  # low medium high
    under: int | None  # bytes
    size: tuple[int | None, int | None, int | None] | None  # (longest, width, height)
    enlarge: bool
    shape: tuple[int, int] | None
    box: tuple[int, int, int, int] | None
    turn: int | None
    keep: bool
    subfolders: bool
    out: str | None  # a plain name, extension included if given
    quality_given: bool = False


def _usage(message):
    return Failure(f"picture: {message}", USAGE)


def _use(option):
    """How `option` is rightly given."""
    action = TAKEN_BY[option][0]
    example = {"size": "--size 1600", "enlarge": "--size 1600 --enlarge", "shape": "--shape 1:1",
               "box": "--box 0,0,800,600", "turn": "--turn 90", "to": "--to jpg", "quality": "--quality low",
               "under": "--under 500KB", "keep-metadata": "--keep-metadata", "out": "-o name"}[option]
    return f"picture {action} <file>... {example}"


def _numbers(pattern, value, smallest, message):
    """The whole numbers `pattern` finds in `value` (None for a missing part), each from `smallest` to MAX_SIDE."""
    match = pattern.fullmatch(str(value).strip())
    if not match:
        raise _usage(message)
    numbers = tuple(None if group is None else int(group) for group in match.groups())
    if any(n is not None and not smallest <= n <= MAX_SIDE for n in numbers):
        raise _usage(message)
    return numbers


def _size(value):
    longest, height, only_height = _numbers(SIZE, value, 1, "--size is 1600, 1200x, x800 or 1200x800 (pixels)")
    if only_height is not None:
        return None, None, only_height
    if "x" in str(value).lower():
        return None, longest, height
    return longest, None, None


def _under(value):
    message = "--under is a size such as 500KB or 2MB (1 KB = 1000 bytes), at most 1000MB"
    match = UNDER.fullmatch(str(value).strip())
    if not match:
        raise _usage(message)
    number = int(Decimal(match[1]) * UNITS[(match[2] or "").lower()])
    if not 1 <= number <= MAX_UNDER:
        raise _usage(message)
    return number


def _box(value):
    message = "--box is X,Y,W,H in pixels from the top left, such as 0,0,800,600"
    box = _numbers(BOX, value, 0, message)
    if not (box[2] and box[3]):
        raise _usage(message)
    return box


def _turn(value):
    for turn in TURNS:
        if str(value) == str(turn):
            return turn
    raise _usage("--turn is 90, 180 or 270 (clockwise)")


def split_out(name):
    """(stem, extension as typed) of a -o name. The extension is "" when it is not one of a picture."""
    stem, _, extension = name.rpartition(".")
    if stem and extension.lower() in (*FORMATS, *NOT_WRITTEN):
        return stem, extension
    return name, ""


def _out(value, to):
    """(the -o name, the format to write). A known extension of the name chooses the format."""
    try:
        name = plain_name(str(value), "out")
    except Failure as e:
        raise _usage(str(e)) from None
    except UnicodeEncodeError:
        raise _usage("--out must be a UTF-8 name") from None
    if name.lstrip(".").lower() in (*FORMATS, *NOT_WRITTEN) and name.startswith("."):
        raise _usage(f"-o {name} is only an extension: put a name before it")
    extension = split_out(name)[1].lower()
    if extension in NOT_WRITTEN:  # the result would be another format under that name
        raise _usage(f"-o cannot end in .{extension}: picture writes jpg, png, webp or avif")
    chosen = FORMATS.get(extension)
    if chosen and to and chosen != to:
        raise _usage(f"--to and the extension of -o {name} name different formats")
    return name, chosen or to


def parse(inputs):
    """The Request the inputs stand for. Raises Failure with the usage error code."""
    action = inputs.get("action")
    if action not in ACTIONS:
        raise _usage(f"unknown action {str(action)[:40]!r}: use one of {', '.join(ACTIONS)}")
    names = inputs.get("files")
    if not (isinstance(names, list) and names and all(isinstance(n, str) and n for n in names)):
        raise _usage(f"name at least one file or folder: picture {action} <file>...")
    given = {key: value for key in TAKEN_BY
             if (value := inputs.get(key)) is not None and value is not False and value != ""}
    for key in given:
        if action not in TAKEN_BY[key]:
            raise _usage(f"--{key} does not belong to {action}: {_use(key)}")

    if action == "resize" and "size" not in given:
        raise _usage(f"resize needs --size: {_use('size')}")
    if action == "crop" and ("shape" in given) == ("box" in given):
        raise _usage("crop needs one of --shape W:H or --box X,Y,W,H")
    if action == "rotate" and "turn" not in given:
        raise _usage(f"rotate needs --turn: {_use('turn')}")
    if "under" in given and "quality" in given:
        raise _usage("--under chooses the quality itself: give --under or --quality, not both")
    quality = str(given.get("quality", "medium" if action == "compress" else "high")).lower()
    if quality not in QUALITIES:
        raise _usage("--quality is low, medium or high")

    to = None
    if "to" in given:
        to = FORMATS.get(str(given["to"]).lower())
        if to is None:
            raise _usage("--to is jpg, png, webp or avif")
    out = None
    if "out" in given:
        out, to = _out(given["out"], to)

    return Request(
        action=action,
        names=tuple(names),
        to=to,
        quality=quality,
        under=_under(given["under"]) if "under" in given else None,
        size=_size(given["size"]) if "size" in given else None,
        enlarge="enlarge" in given,
        shape=_numbers(SHAPE, given["shape"], 1, "--shape is W:H, such as 1:1 or 16:9")
        if "shape" in given else None,
        box=_box(given["box"]) if "box" in given else None,
        turn=_turn(given["turn"]) if "turn" in given else None,
        keep="keep-metadata" in given,
        subfolders="subfolders" in given,
        out=out,
        quality_given="quality" in given,
    )
