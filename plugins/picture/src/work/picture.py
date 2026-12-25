"""The child process: does one action to the untrusted image on standard input and writes one JSON line on standard
output, {"format", "width", "height", "size", "notes", "location", "hidden"} or {"error": code}. Run as
`picture.py <request as JSON> <descriptor of the empty result file, or -1>`. Nothing of the file goes into an error."""

import errno
import hashlib
import io
import json
import os
import resource
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # -I leaves it out

from image import edit, hidden, load, save
from image.errors import Refused

MEMORY = 1_500_000_000  # bytes of address space
MOST_OUTPUT = 1_000_000_000  # bytes of the result


def _limit(kind, most):
    hard = resource.getrlimit(kind)[1]
    most = most if hard == resource.RLIM_INFINITY else min(most, hard)
    resource.setrlimit(kind, (most, most))


def _answer(format, size, length, notes=(), location=False, hidden=False):
    return {"format": format, "width": size[0], "height": size[1], "size": length, "notes": list(dict.fromkeys(notes)),
            "location": location, "hidden": hidden}


def info(file):
    header = load.header(file)
    file.seek(0)
    data = file.read()
    return _answer(header.format, (header.width, header.height), len(data),
                   location=hidden.holds_location(header.exif, header.xmp, data)
                   or any(hidden.holds_location(exif, xmp) for exif, xmp in header.others),
                   hidden=hidden.holds_hidden(data, header.exif, header.xmp))


def _look(img):
    """What two images share only if they look the same. In parts, so that no second copy of the pixels is made."""
    seen = hashlib.sha256()
    for top in range(0, img.height, 64):
        seen.update(img.crop((0, top, img.width, min(top + 64, img.height))).tobytes())
    return img.mode, img.size, seen.digest()


def _loaded(data):
    """(format, rotation mark, look) of an image; its pixels are gone again."""
    loaded = load.read(io.BytesIO(data))
    return loaded.format, loaded.mark, _look(loaded.img)


def strip(file, to):
    """(the file without its hidden data, format, size as seen, no notes)"""
    original = file.read()
    try:
        data = hidden.strip(original)
    except Refused as e:
        if e.code == "strip":
            load.header(file)  # says so when it is no image at all
        raise
    format, mark, wanted = _loaded(original)  # the picture data itself has not been looked at yet
    if to and to != format:
        raise Refused("name")
    if _loaded(data)[2] != wanted:  # the mark sits where only the decoder looks for it
        data = hidden.strip(original, mark)
        if _loaded(data)[2] != wanted:
            raise Refused("strip")
    return data, format, wanted[1], ()


def _edited(img, request):
    if request["size"]:
        return edit.resize(img, request["size"], request["enlarge"])
    if request["shape"]:
        return edit.crop_shape(img, request["shape"])
    if request["box"]:
        return edit.crop_box(img, request["box"])
    if request["turn"]:
        return edit.turn(img, request["turn"])
    return img


def change(file, request):
    """(the new file, its format, its size in pixels, notes)"""
    original = os.fstat(file.fileno()).st_size
    loaded = load.read(file)
    img = _edited(loaded.img, request)
    shrunk = bool(request["size"]) and img.width < loaded.img.width  # its colour, at half the size, is then sharper
    format = save.target(loaded.format, request["action"], request["to"])
    xmp = hidden.kept_xmp(loaded.xmp) if request["keep"] else None
    if request["keep"] and loaded.xmp and not xmp:
        loaded.notes.append("xmp")
    data, notes = save.encode(
        img, format, quality=request["quality"], under=request["under"], quality_given=request["quality_given"],
        below=original if request["action"] == "compress" else None, profile=loaded.profile,
        exif=hidden.kept_exif(loaded.exif, img.size) if request["keep"] else None, xmp=xmp,
        halved=loaded.halved and not shrunk)
    return data, format, img.size, [*loaded.notes, *notes]


def _store(data, fd):
    try:
        rest = memoryview(data)
        while rest:
            rest = rest[os.write(fd, rest):]
        os.close(fd)  # some file systems say only here that the disk is full
    except OSError as e:
        codes = {errno.ENOSPC: "full", errno.EDQUOT: "full", errno.EFBIG: "big"}
        raise Refused(codes.get(e.errno or 0, "damaged")) from None


def work(request, fd):
    file = os.fdopen(0, "rb")
    if request["action"] == "info":
        return info(file)
    data, format, size, notes = strip(file, request["to"]) if request["action"] == "strip" else change(file, request)
    _store(data, fd)
    return _answer(format, size, len(data), notes)


def main(argv):
    if sys.platform == "linux":  # macOS refuses to set it
        _limit(resource.RLIMIT_AS, MEMORY)
    _limit(resource.RLIMIT_FSIZE, MOST_OUTPUT)
    try:
        answer = work(json.loads(argv[0]), int(argv[1]))
    except Refused as e:
        answer = {"error": e.code} if e.reached is None else {"error": e.code, "reached": e.reached}
    except MemoryError:
        answer = {"error": "memory"}
    except Exception:  # whatever a hostile file sets off
        answer = {"error": "damaged"}
    sys.stdout.write(json.dumps(answer) + "\n")


if __name__ == "__main__":
    main(sys.argv[1:])
